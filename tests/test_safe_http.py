"""Requests that carry a key: no redirect to another host, and a size limit. Real sockets, loopback only."""

import http.server
import threading
import urllib.error
import urllib.request

import pytest

from dubtitlerr.core import safe_http
from dubtitlerr.core.refs import jimaku


@pytest.fixture
def server():
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("X-Key")))
            port = self.server.server_address[1]
            to = {"/away": f"http://localhost:{port}/stolen", "/here": f"http://127.0.0.1:{port}/ok"}.get(self.path)
            self.send_response(302 if to else 200)
            if to:
                self.send_header("Location", to)
            self.send_header("Content-Length", "0" if to else "5")
            self.end_headers()
            if not to:
                self.wfile.write(b"hello")

        def log_message(self, *_args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", seen
    srv.shutdown()
    srv.server_close()


def _get(url):
    return safe_http.open_same_host(urllib.request.Request(url, headers={"X-Key": "sekrit"}), 5)


def test_the_key_is_not_sent_to_another_host(server):
    base, seen = server
    with pytest.raises(urllib.error.HTTPError):
        _get(base + "/away")
    assert [path for path, _ in seen] == ["/away"]


def test_a_redirect_on_the_same_host_still_works(server):
    base, seen = server
    with _get(base + "/here") as r:
        assert safe_http.read_limited(r) == b"hello"
    assert seen[-1] == ("/ok", "sekrit")


def test_an_answer_over_the_limit_is_refused(server):
    with _get(server[0] + "/ok") as r, pytest.raises(safe_http.TooLarge):
        safe_http.read_limited(r, limit=4)


def test_jimaku_checks_a_redirect_before_following_it():
    handler = jimaku._CheckedRedirect()
    req = urllib.request.Request("https://jimaku.cc/api/x", headers={"Authorization": "sekrit"})
    with pytest.raises(jimaku.JimakuError):
        handler.redirect_request(req, None, 302, "Found", {}, "https://example.com/x")
    assert handler.redirect_request(req, None, 302, "Found", {}, "https://jimaku.cc/y").full_url == "https://jimaku.cc/y"


@pytest.mark.parametrize(
    ("old", "new", "same"),
    [
        ("http://nas:32400/a", "http://nas:32400/b", True),
        ("http://nas:32400/a", "http://nas:9999/b", False),
        ("https://nas/a", "https://nas:443/b", True),
        ("http://nas/a", "https://nas/a", True),
        ("http://nas:8096/a", "https://nas:8096/a", True),
        ("http://nas:8096/a", "https://nas:9999/a", False),
        ("https://nas/a", "http://nas/a", False),
        ("https://nas/a", "https://other/a", False),
    ],
)
def test_another_port_is_another_server(old, new, same):
    from urllib.parse import urlsplit

    assert safe_http._same_server(urlsplit(old), urlsplit(new)) is same
