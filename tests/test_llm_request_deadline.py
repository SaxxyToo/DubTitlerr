"""LLM_TIMEOUT_READ is a per-socket-read timeout, not a request deadline.

A server that accepts the connection and trickles one byte every few seconds never trips the
read timeout, so the ollama/llamacpp branches of ``common.llm_chat`` (punctuation restoration,
restoration._ask, the glossary stages) could hang a whole sweep on one sick local server.
repair_http has a wall-clock watchdog for exactly this; the transport in common did not.
"""

import socket
import threading
import time

from dubtitlerr.core import common


def test_post_json_gives_up_on_a_trickling_server_at_the_wall_clock_deadline(monkeypatch):
    monkeypatch.setenv("LLM_REQUEST_DEADLINE", "1")
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    stop = threading.Event()

    def trickle():
        try:
            conn, _ = srv.accept()
        except OSError:
            return
        try:
            conn.recv(65536)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n")
            while not stop.is_set():
                conn.sendall(b"{")
                time.sleep(0.2)
        except OSError:
            pass
        finally:
            conn.close()

    t = threading.Thread(target=trickle, daemon=True)
    t.start()
    try:
        t0 = time.monotonic()
        out = common.llm_chat("P", backend="llamacpp", llamacpp_url=f"http://127.0.0.1:{port}/v1/chat/completions")
        elapsed = time.monotonic() - t0
        assert out == ""
        assert elapsed < 6, f"llm_chat hung on a trickling server for {elapsed:.1f}s"
    finally:
        stop.set()
        srv.close()
