"""URL validation: the guard between "index any repo" and "fetch anything".

Pure functions, no database needed.
"""

import pytest

from app.repos import RepoError, repo_name, validate_repo_url

ALLOWED = ["github.com", "gitlab.com"]


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://github.com/pallets/flask", "https://github.com/pallets/flask"),
        ("https://github.com/pallets/flask/", "https://github.com/pallets/flask"),
        ("https://github.com/pallets/flask.git", "https://github.com/pallets/flask.git"),
        ("  https://gitlab.com/group/sub/project ", "https://gitlab.com/group/sub/project"),
        ("https://GitHub.com/pallets/flask", "https://GitHub.com/pallets/flask"),
    ],
)
def test_accepts_public_https_urls_on_allowed_hosts(url, expected):
    assert validate_repo_url(url, ALLOWED) == expected


@pytest.mark.parametrize(
    "url, reason",
    [
        ("http://github.com/pallets/flask", "https"),
        ("git@github.com:pallets/flask.git", "https"),
        ("file:///etc/passwd", "https"),
        ("https://169.254.169.254/latest/meta-data", "not allowed"),
        ("https://localhost/owner/repo", "not allowed"),
        ("https://internal.example.com/owner/repo", "not allowed"),
        ("https://github.com.evil.com/owner/repo", "not allowed"),
        ("https://user:token@github.com/owner/repo", "credentials"),
        ("https://github.com/pallets", "owner/repo"),
        ("https://github.com/pallets/flask?x=1", "query"),
        ("", "https"),
    ],
)
def test_rejects_unsafe_or_malformed_urls(url, reason):
    with pytest.raises(RepoError) as exc:
        validate_repo_url(url, ALLOWED)
    assert reason in str(exc.value)


def test_wildcard_allows_any_https_host():
    assert validate_repo_url("https://git.mycompany.dev/a/b", ["*"]) == "https://git.mycompany.dev/a/b"


def test_repo_name_strips_dot_git_and_slash():
    assert repo_name("https://github.com/pallets/flask.git") == "flask"
    assert repo_name("https://github.com/pallets/flask/") == "flask"
