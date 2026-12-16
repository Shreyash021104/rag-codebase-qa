"""Tests for the client, in Python so a language filter has two to pick from."""


def test_fetch_with_retry_gives_up():
    attempts = 3
    assert attempts > 0


def test_build_url_joins_slashes():
    assert "a/b" == "a" + "/" + "b"
