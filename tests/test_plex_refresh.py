"""plex_refresh: the token belongs in a header, not in the URL.

A refresh URL with ``?X-Plex-Token=`` in it is written to Plex's own access log, to any reverse
proxy in front of it, and to any capture file on the way. Plex accepts the header form, so the
token goes there and only the (non-secret) folder path stays in the query.
"""

import urllib.error

import pytest

from dubtitlerr.pipeline import plex_refresh

TOKEN = "plex-secret-token"  # gitleaks:allow -- test fixture, not a credential
BASE = "http://127.0.0.1:32400"


class _Response:
    def read(self):
        return b""


def _recording_opener(seen):
    def opener(request, timeout=None):
        seen["url"] = request.full_url
        seen["token"] = request.get_header("X-plex-token")
        seen["timeout"] = timeout
        return _Response()

    return opener


def _refresh(opener, environ=None, **kwargs):
    env = {"PLEX_URL": BASE, "PLEX_TOKEN": TOKEN, **(environ or {})}
    return plex_refresh.refresh(environ=env, opener=opener, **kwargs)


def test_the_token_is_a_header_value_never_a_query_parameter():
    seen = {}
    line = _refresh(_recording_opener(seen), {"PLEX_SECTION": "3", "PLEX_PATH": "/tv/Show S01"})
    assert seen["url"] == f"{BASE}/library/sections/3/refresh?path=/tv/Show%20S01"
    assert "X-Plex-Token" not in seen["url"] and TOKEN not in seen["url"]
    assert seen["token"] == TOKEN
    assert seen["timeout"] == 20.0
    assert line == "plex refreshed: 3"


def test_no_path_means_no_query_string_and_the_default_section():
    seen = {}
    assert _refresh(_recording_opener(seen)) == "plex refreshed: 7"
    assert seen["url"] == f"{BASE}/library/sections/7/refresh"


def test_a_missing_url_or_token_is_a_system_exit_naming_the_variable():
    with pytest.raises(SystemExit) as excinfo:
        plex_refresh.refresh(environ={"PLEX_TOKEN": TOKEN})
    assert "PLEX_URL" in str(excinfo.value)
    with pytest.raises(SystemExit) as excinfo:
        plex_refresh.refresh(environ={"PLEX_URL": BASE})
    assert "PLEX_TOKEN" in str(excinfo.value)


def test_a_failure_names_the_cause_but_never_the_request():
    def opener(request, timeout=None):
        raise OSError(f"connection refused: {request.full_url}")

    message = _refresh(opener)
    assert message.startswith("plex refresh fail: ")
    assert "OSError" in message
    assert TOKEN not in message and "127.0.0.1" not in message


def test_an_http_error_is_reported_by_class_only():
    def opener(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, None)

    message = _refresh(opener)
    assert "HTTPError" in message
    assert TOKEN not in message


def test_the_cli_label_wins_over_the_section_number():
    seen = {}
    assert _refresh(_recording_opener(seen), label="watch") == "plex refreshed: watch"
    assert seen["url"] == f"{BASE}/library/sections/7/refresh"
