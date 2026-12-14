"""Streaming answers: the /ask/stream SSE endpoint, the event sequence behind
it, both LLM providers' streaming code, and permalinks on sources.

The endpoint tests index the fixture repo with the same offline stand-ins as
test_mcp (no network, no model download) and swap the LLM for a fake, so
they check our behaviour, not a provider's.
"""

import json
import os
import sys
import types

import pytest

from app import llm, repos
from tests.test_mcp import SAMPLE_URL, _call, _wait_ready, offline_pipeline  # noqa: F401

needs_db = pytest.mark.skipif(
    not os.environ.get("DATABASE_URL"),
    reason="DATABASE_URL not set (needs a Postgres+pgvector instance)",
)


def _parse_sse(body: str) -> list[tuple[str, dict]]:
    events = []
    for block in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        events.append((lines["event"], json.loads(lines["data"])))
    return events


@pytest.fixture
def client(offline_pipeline):  # noqa: F811
    from starlette.testclient import TestClient

    from app.main import app

    with TestClient(app, base_url="http://localhost:8000") as c:
        yield c


@pytest.fixture
def ready_repo(client):
    _call("index_repo", url=SAMPLE_URL)
    _wait_ready("sample_repo")
    return repos.resolve_repo("sample_repo")


def _ask(client, repo_id, question):
    return client.post(f"/api/repos/{repo_id}/ask/stream", json={"question": question})


# ---------------------------------------------------------------- endpoint


@needs_db
def test_stream_without_llm_key_sends_sources_then_done(client, ready_repo, monkeypatch):
    monkeypatch.setattr(llm, "llm_available", lambda: False)
    r = _ask(client, ready_repo["id"], "where is parseConfig?")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"].startswith("no-cache")

    events = _parse_sse(r.text)
    assert [e for e, _ in events] == ["sources", "done"]
    sources = events[0][1]
    assert sources["llm_configured"] is False
    assert sources["sources"][0]["file_path"] == "src/config_loader.py"
    assert isinstance(sources["retrieval_ms"], int)
    assert events[1][1]["answer_chars"] == 0 and events[1][1]["usage"] is None


@needs_db
def test_stream_sends_sources_before_tokens_and_tokens_in_order(client, ready_repo, monkeypatch):
    seen_chunks = []

    def fake_stream(question, chunks, usage=None):
        seen_chunks.extend(chunks)
        yield "parseConfig is defined "
        yield "in (src/config_loader.py:4)."
        usage.update(input_tokens=321, output_tokens=12)

    monkeypatch.setattr(llm, "llm_available", lambda: True)
    monkeypatch.setattr(llm, "stream_answer", fake_stream)
    events = _parse_sse(_ask(client, ready_repo["id"], "where is parseConfig?").text)

    names = [e for e, _ in events]
    assert names == ["sources", "token", "token", "done"]
    answer = "".join(d["text"] for e, d in events if e == "token")
    assert answer == "parseConfig is defined in (src/config_loader.py:4)."
    # The model was given exactly the sources the user was shown.
    assert [c.file_path for c in seen_chunks] == [s["file_path"] for s in events[0][1]["sources"]]
    done = events[-1][1]
    assert done["answer_chars"] == len(answer)
    assert done["usage"] == {"input_tokens": 321, "output_tokens": 12}
    assert done["first_token_ms"] is not None and done["total_ms"] >= done["first_token_ms"]


@needs_db
def test_provider_failure_mid_answer_ends_with_error_event(client, ready_repo, monkeypatch):
    def failing_stream(question, chunks, usage=None):
        yield "Partial "
        raise ConnectionError("upstream reset; api_key=sk-should-not-leak")

    monkeypatch.setattr(llm, "llm_available", lambda: True)
    monkeypatch.setattr(llm, "stream_answer", failing_stream)
    r = _ask(client, ready_repo["id"], "how does retry backoff work")
    assert r.status_code == 200
    events = _parse_sse(r.text)
    assert [e for e, _ in events] == ["sources", "token", "error"]
    err = events[-1][1]
    assert "ConnectionError" in err["message"] and err["answer_chars"] == len("Partial ")
    assert "sk-should-not-leak" not in r.text


@needs_db
def test_bad_requests_fail_before_the_stream_starts(client, ready_repo):
    r = _ask(client, 999, "anything")
    assert r.status_code == 404 and r.json()["detail"] == "Repo not found"

    r = _ask(client, ready_repo["id"], "   ")
    assert r.status_code == 400 and "must not be empty" in r.json()["detail"]

    pending = repos.create_repo("https://github.com/example/not_indexed")
    r = _ask(client, pending["id"], "anything")
    assert r.status_code == 409 and "not ready yet" in r.json()["detail"]


@needs_db
def test_stopping_the_stream_closes_the_llm_request(ready_repo, monkeypatch):
    closed = []

    def endless(question, chunks, usage=None):
        try:
            while True:
                yield "word "
        finally:
            closed.append(True)  # stands in for the provider's `with` block exiting

    monkeypatch.setattr(llm, "llm_available", lambda: True)
    monkeypatch.setattr(llm, "stream_answer", endless)
    events = repos.ask_stream(ready_repo, "how does retry backoff work")
    assert next(events)[0] == "sources"
    assert next(events) == ("token", {"text": "word "})
    events.close()  # what the server does when the browser disconnects
    assert closed == [True]


@needs_db
def test_sources_carry_permalinks_in_rest_and_mcp(client, ready_repo, monkeypatch):
    monkeypatch.setattr(llm, "llm_available", lambda: False)
    sources = _parse_sse(_ask(client, ready_repo["id"], "parseConfig").text)[0][1]["sources"]
    top = sources[0]
    # The fixture is copied, not cloned, so no commit was recorded: HEAD.
    assert top["url"] == (
        f"https://github.com/example/sample_repo/blob/HEAD/src/config_loader.py"
        f"#L{top['start_line']}-L{top['end_line']}"
    )
    hits = _call("search_code", repo="sample_repo", query="parseConfig", limit=1)
    assert "https://github.com/example/sample_repo/blob/HEAD/src/config_loader.py#L4-" in hits


@needs_db
def test_web_ui_uses_the_streaming_endpoint(client):
    page = client.get("/").text
    assert "/ask/stream" in page and 'id="stop-btn"' in page


# ---------------------------------------------------------------- permalinks


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://github.com/pallets/click", "https://github.com/pallets/click/blob/abc123/src/a b.py#L3-L9"),
        ("https://github.com/pallets/click.git", "https://github.com/pallets/click/blob/abc123/src/a b.py#L3-L9"),
        ("https://gitlab.com/g/sub/p", "https://gitlab.com/g/sub/p/-/blob/abc123/src/a b.py#L3-9"),
        ("https://codeberg.org/o/r", "https://codeberg.org/o/r/src/commit/abc123/src/a b.py#L3-L9"),
        ("https://bitbucket.org/o/r", "https://bitbucket.org/o/r/src/abc123/src/a b.py#lines-3:9"),
    ],
)
def test_source_url_per_host(url, expected):
    assert repos.source_url(url, "abc123", "src/a b.py", 3, 9) == expected.replace(" ", "%20")


def test_source_url_unknown_host_and_missing_commit():
    assert repos.source_url("https://git.internal.example/o/r", "abc", "x.py", 1, 2) is None
    assert repos.source_url("https://github.com/o/r", None, "x.py", 1, 2) == (
        "https://github.com/o/r/blob/HEAD/x.py#L1-L2"
    )


# ---------------------------------------------------------------- providers
# Fake SDK modules, so the provider code paths run without network or keys.


class _FakeAnthropicStream:
    def __init__(self, log):
        self.log = log
        self.text_stream = iter(["Hel", "lo"])

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.log.append("closed")

    def get_final_message(self):
        usage = types.SimpleNamespace(input_tokens=50, output_tokens=2)
        return types.SimpleNamespace(usage=usage)


def _install_fake_anthropic(monkeypatch, log):
    class Messages:
        def stream(self, **kwargs):
            log.append(kwargs)
            return _FakeAnthropicStream(log)

    class Anthropic:
        def __init__(self, api_key):
            self.messages = Messages()

    monkeypatch.setitem(sys.modules, "anthropic", types.SimpleNamespace(Anthropic=Anthropic))
    monkeypatch.setattr(llm, "active_provider", lambda: "anthropic")


def _chunk():
    from app.retrieval import RetrievedChunk

    return [RetrievedChunk(1, "a.py", 1, 3, "f", "def f(): pass", 1.0)]


def test_anthropic_stream_yields_text_and_usage(monkeypatch):
    log = []
    _install_fake_anthropic(monkeypatch, log)
    usage = {}
    assert list(llm.stream_answer("q?", _chunk(), usage)) == ["Hel", "lo"]
    assert usage == {"input_tokens": 50, "output_tokens": 2}
    assert log[0]["max_tokens"] == llm.MAX_ANSWER_TOKENS and "a.py:1-3" in log[0]["messages"][0]["content"]
    assert log[-1] == "closed"
    assert llm.synthesize_answer("q?", _chunk()) == "Hello"


def test_anthropic_stream_closes_when_caller_stops_early(monkeypatch):
    log = []
    _install_fake_anthropic(monkeypatch, log)
    gen = llm.stream_answer("q?", _chunk())
    assert next(gen) == "Hel"
    gen.close()
    assert log[-1] == "closed"


def test_groq_stream_yields_text_and_usage(monkeypatch):
    calls = []

    def ev(text=None, usage=None):
        choices = [] if text is None else [types.SimpleNamespace(delta=types.SimpleNamespace(content=text))]
        return types.SimpleNamespace(choices=choices, usage=usage)

    class Stream:
        def __iter__(self):
            yield ev("Hi")
            yield ev("")  # role-only / empty deltas are skipped
            yield ev(" there")
            yield ev(usage=types.SimpleNamespace(prompt_tokens=40, completion_tokens=3))

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            calls.append("closed")

    class Completions:
        def create(self, **kwargs):
            calls.append(kwargs)
            return Stream()

    class OpenAI:
        def __init__(self, api_key, base_url):
            self.chat = types.SimpleNamespace(completions=Completions())

    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=OpenAI))
    monkeypatch.setattr(llm, "active_provider", lambda: "groq")
    usage = {}
    assert "".join(llm.stream_answer("q?", _chunk(), usage)) == "Hi there"
    assert usage == {"input_tokens": 40, "output_tokens": 3}
    assert calls[0]["stream"] is True and calls[0]["stream_options"] == {"include_usage": True}
    assert calls[-1] == "closed"


def test_no_provider_raises(monkeypatch):
    monkeypatch.setattr(llm, "active_provider", lambda: None)
    with pytest.raises(RuntimeError):
        list(llm.stream_answer("q?", _chunk()))
