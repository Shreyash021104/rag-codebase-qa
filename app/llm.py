"""Answer synthesis, grounded strictly in retrieved chunks.

Two interchangeable providers behind one function:
  - Anthropic (Claude) via the anthropic SDK
  - Groq (Llama etc.) via the openai SDK pointed at Groq's OpenAI-compatible
    endpoint — generous free tier, which keeps the whole stack at $0

Provider is auto-detected from which API key is configured (Anthropic wins
if both are set; override with LLM_PROVIDER=groq). Both stream: the web UI
shows the answer as it is written (stream_answer). With neither configured,
the API degrades gracefully: it returns the retrieved chunks with citations,
just without a synthesized prose answer — the whole pipeline stays usable
and testable with zero API dependency.
"""

from collections.abc import Iterator

from .config import (
    ANTHROPIC_API_KEY,
    ANTHROPIC_MODEL,
    GROQ_API_KEY,
    GROQ_BASE_URL,
    GROQ_MODEL,
    LLM_PROVIDER,
)
from .retrieval import RetrievedChunk

# Upper bound on answer length; also the most output tokens one question can cost.
MAX_ANSWER_TOKENS = 1024

SYSTEM_PROMPT = """You are a codebase Q&A assistant. Answer questions about a \
repository using ONLY the code excerpts provided. Rules:

- Ground every claim in the excerpts. If they don't contain the answer, say \
so plainly — do not guess or fill gaps from general knowledge.
- Cite as you go, using the format (file_path:start_line) after each claim, \
e.g. "Authentication is handled by a JWT middleware (src/auth/middleware.ts:8)."
- Be concise and concrete. Prefer naming the actual functions/files involved \
over describing patterns abstractly."""


def active_provider() -> str | None:
    if LLM_PROVIDER in ("anthropic", "groq"):
        # Explicit override — but only honor it if that provider has a key.
        key = ANTHROPIC_API_KEY if LLM_PROVIDER == "anthropic" else GROQ_API_KEY
        return LLM_PROVIDER if key else None
    if ANTHROPIC_API_KEY:
        return "anthropic"
    if GROQ_API_KEY:
        return "groq"
    return None


def llm_available() -> bool:
    return active_provider() is not None


def _format_context(chunks: list[RetrievedChunk]) -> str:
    parts = []
    for i, c in enumerate(chunks, 1):
        symbol = f" ({c.symbol})" if c.symbol else ""
        parts.append(
            f"[Excerpt {i}] {c.file_path}:{c.start_line}-{c.end_line}{symbol}\n"
            f"```\n{c.content}\n```"
        )
    return "\n\n".join(parts)


def _user_message(question: str, chunks: list[RetrievedChunk]) -> str:
    return (
        f"Code excerpts from the repository:\n\n{_format_context(chunks)}\n\n"
        f"Question: {question}"
    )


def stream_answer(
    question: str, chunks: list[RetrievedChunk], usage: dict | None = None
) -> Iterator[str]:
    """Yield the answer as it is generated, a few characters at a time.

    The provider's HTTP stream lives inside this generator, so if the caller
    stops iterating (the user pressed Stop or closed the tab, and the server
    closes the generator), the `with` block exits and the request to the LLM
    is closed too: no more tokens are generated or billed.

    If `usage` is given, it is filled with token counts once the provider
    reports them ({"input_tokens": .., "output_tokens": ..}); providers that
    don't report usage on a stream leave it empty.
    """
    provider = active_provider()
    if provider == "anthropic":
        import anthropic

        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        with client.messages.stream(
            model=ANTHROPIC_MODEL,
            max_tokens=MAX_ANSWER_TOKENS,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": _user_message(question, chunks)}],
        ) as stream:
            yield from stream.text_stream
            if usage is not None:
                final = stream.get_final_message()
                usage["input_tokens"] = final.usage.input_tokens
                usage["output_tokens"] = final.usage.output_tokens
        return

    if provider == "groq":
        from openai import OpenAI

        client = OpenAI(api_key=GROQ_API_KEY, base_url=GROQ_BASE_URL)
        stream = client.chat.completions.create(
            model=GROQ_MODEL,
            max_tokens=MAX_ANSWER_TOKENS,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": _user_message(question, chunks)},
            ],
            stream=True,
            stream_options={"include_usage": True},
        )
        with stream:
            for event in stream:
                if event.choices:
                    text = event.choices[0].delta.content
                    if text:
                        yield text
                if usage is not None and getattr(event, "usage", None):
                    usage["input_tokens"] = event.usage.prompt_tokens
                    usage["output_tokens"] = event.usage.completion_tokens
        return

    raise RuntimeError("No LLM provider configured")


def synthesize_answer(question: str, chunks: list[RetrievedChunk]) -> str:
    """The whole answer at once (used by the MCP ask_codebase tool, whose
    callers want one tool result rather than a stream)."""
    return "".join(stream_answer(question, chunks))
