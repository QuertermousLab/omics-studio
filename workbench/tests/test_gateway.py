"""Tests of the Python gateway (gateway/gateway.py) against stub backends on localhost: request framing (no request
smuggling), WebSocket upgrades only to JupyterLab, timeouts, redirects and error answers.

    python3 -m unittest discover workbench/tests
"""

import hashlib
import http.client
import http.server
import io
import json
import socket
import sys
import threading
import time
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP.parent / "gateway"))

import gateway as gw  # noqa: E402


class Backend(http.server.BaseHTTPRequestHandler):
    """A standard-library backend like ours: HTTP/1.1 keep-alive, GET handlers that never read a body."""

    protocol_version = "HTTP/1.1"

    def record(self):
        self.server.seen.append({"command": self.command, "path": self.path, "headers": dict(self.headers.items()),
                                 "xff": self.headers.get("X-Forwarded-For"), "xfh": self.headers.get_all("X-Forwarded-Host")})

    def answer(self, status, body, extra=()):
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        self.record()
        if self.path.startswith("/great/slow"):
            time.sleep(float(self.path.split("=")[1]))
        if self.path.startswith("/great/big"):
            size = int(self.path.split("=")[1])
            self.send_response(200)
            self.send_header("Content-Length", str(size))
            self.end_headers()
            for _ in range(size // 65536):
                self.wfile.write(b"x" * 65536)
            return
        if self.path.startswith("/great/nocontent"):
            self.send_response(204)
            self.end_headers()
            return
        self.answer(200, b"ok " + self.path.encode())

    do_HEAD = do_DELETE = do_OPTIONS = do_GET

    def do_POST(self):
        self.record()
        if self.path.startswith("/great/reject"):
            self.close_connection = True
            return self.answer(413, b"too large", [("Connection", "close")])
        if (self.headers.get("Transfer-Encoding") or "").lower() == "chunked":
            data = b""
            while True:
                line = self.rfile.readline()
                if not line:
                    return  # the gateway gave up on the body
                size = int(line.split(b";")[0], 16)
                if size == 0:
                    self.rfile.readline()
                    break
                data += self.rfile.read(size)
                self.rfile.readline()
        else:
            data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.answer(200, json.dumps({"length": len(data), "sha": hashlib.sha256(data).hexdigest()}).encode())

    def log_message(self, *a):
        pass


class RawJupyter:
    """A JupyterLab stand-in on a raw socket: /api/kernels/... upgrades (101, then echoes); anything else is answered
    200 and the connection kept open (as a standard-library server that ignores Upgrade would)."""

    def __init__(self):
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.heads = []
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self.one, args=(conn,), daemon=True).start()

    def one(self, conn):
        buf = b""
        try:
            while True:
                while b"\r\n\r\n" not in buf:
                    data = conn.recv(65536)
                    if not data:
                        return
                    buf += data
                head, buf = buf.split(b"\r\n\r\n", 1)
                self.heads.append(head.decode("latin-1"))
                if head.split()[1].startswith(b"/api/kernels/"):
                    conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\nhello")
                    if buf:
                        conn.sendall(buf)
                    while True:
                        data = conn.recv(65536)
                        if not data:
                            return
                        conn.sendall(data)
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nno")
        except OSError:
            pass
        finally:
            conn.close()

    def close(self):
        self.sock.close()


class RawBackend:
    """A backend that answers every connection with fixed bytes and closes (broken responses)."""

    def __init__(self, response):
        self.response = response
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            try:
                conn.settimeout(5)
                buf = b""
                while b"\r\n\r\n" not in buf:
                    data = conn.recv(65536)
                    if not data:
                        break
                    buf += data
                conn.sendall(self.response)
            except OSError:
                pass
            finally:
                conn.close()

    def close(self):
        self.sock.close()


def read_all(sock, timeout=10):
    """Everything the gateway sends until it closes the connection (or timeout)."""
    sock.settimeout(timeout)
    data = b""
    try:
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            data += chunk
    except socket.timeout:
        pass
    return data


class GatewayTest(unittest.TestCase):
    def setUp(self):
        self.saved_keepalive = gw.KEEPALIVE_TIMEOUT
        self.backends = {}
        for name in ("hub", "canvas", "workbench", "auth", "great", "alphagenome"):
            b = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Backend)
            b.daemon_threads = True
            b.seen = []
            threading.Thread(target=b.serve_forever, args=(0.05,), daemon=True).start()
            self.backends[name] = b
        self.jupyter = RawJupyter()
        self.extra = []
        self.gateway = self.start_gateway()

    def start_gateway(self, **ports):
        g = gw.Server(("127.0.0.1", 0), gw.Gateway)
        g.ports = {k: v.server_address[1] for k, v in self.backends.items()}
        g.ports["jupyter"] = self.jupyter.port
        g.ports.update(ports)
        g.server_name_, g.log, g.log_lock = "test", io.StringIO(), threading.Lock()
        threading.Thread(target=g.serve_forever, args=(0.05,), daemon=True).start()
        self.extra.append(g)
        return g

    def tearDown(self):
        gw.KEEPALIVE_TIMEOUT = self.saved_keepalive
        for g in self.extra:
            g.shutdown()
            g.server_close()
        for b in self.backends.values():
            b.shutdown()
            b.server_close()
        self.jupyter.close()

    @property
    def port(self):
        return self.gateway.server_address[1]

    def connect(self):
        return socket.create_connection(("127.0.0.1", self.port), timeout=10)

    def seen(self, name="great"):
        return self.backends[name].seen

    # ------------------------------------------------------------ 1. WebSocket upgrades

    def test_upgrade_outside_jupyter_is_proxied_with_x_forwarded_for(self):
        s = self.connect()
        s.sendall(b"GET /great/ HTTP/1.1\r\nHost: t\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n"
                  b"GET /great/second HTTP/1.1\r\nHost: t\r\nConnection: close\r\n\r\n")
        data = read_all(s)
        s.close()
        self.assertEqual(data.count(b"HTTP/1.1 200"), 2)
        self.assertNotIn(b"101", data.split(b"\r\n")[0])
        self.assertEqual([r["path"] for r in self.seen()], ["/great/", "/great/second"])
        self.assertTrue(all(r["xff"] == "127.0.0.1" for r in self.seen()))
        self.assertNotIn("Upgrade", self.seen()[0]["headers"])
        self.assertEqual(self.jupyter.heads, [])

    def test_upgrade_to_jupyter_that_is_refused_is_one_response_then_closed(self):
        s = self.connect()
        s.sendall(b"GET /lab/x HTTP/1.1\r\nHost: t\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n"
                  b"GET /lab/second HTTP/1.1\r\nHost: t\r\n\r\n")
        data = read_all(s)
        s.close()
        self.assertTrue(data.startswith(b"HTTP/1.1 200"), data)
        self.assertTrue(data.endswith(b"\r\n\r\nno"), data)
        self.assertEqual(data.count(b"HTTP/1.1"), 1)
        time.sleep(0.2)
        self.assertEqual(len(self.jupyter.heads), 1)  # the pipelined request never reached JupyterLab
        self.assertIn("X-Forwarded-For: 127.0.0.1", self.jupyter.heads[0])
        self.assertNotIn(" 101 ", self.gateway.log.getvalue())

    def test_upgrade_to_jupyter_relays_both_ways_after_101(self):
        s = self.connect()
        s.sendall(b"GET /api/kernels/k/channels HTTP/1.1\r\nHost: t\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                  b"Sec-WebSocket-Key: abc\r\nSec-WebSocket-Version: 13\r\n\r\n")
        s.settimeout(10)
        data = b""
        while not data.endswith(b"hello"):
            data += s.recv(65536)
        self.assertTrue(data.startswith(b"HTTP/1.1 101"), data)
        s.sendall(b"ping-frame")
        echo = b""
        while len(echo) < 10:
            echo += s.recv(65536)
        self.assertEqual(echo, b"ping-frame")
        s.close()
        self.assertIn("Sec-WebSocket-Key: abc", self.jupyter.heads[0])
        self.assertIn('" 101 ', self.gateway.log.getvalue())

    def test_upgrade_without_jupyter_is_proxied_or_404(self):
        g = self.start_gateway(jupyter=0)
        s = socket.create_connection(("127.0.0.1", g.server_address[1]), timeout=10)
        s.sendall(b"GET /api/kernels/k HTTP/1.1\r\nHost: t\r\nUpgrade: websocket\r\nConnection: close\r\n\r\n")
        self.assertTrue(read_all(s).startswith(b"HTTP/1.1 404"))
        s.close()

    # ------------------------------------------------------------ 2. request framing (smuggling)

    def test_body_on_get_is_never_a_second_request(self):
        smuggled = b"GET /great/smuggled HTTP/1.1\r\nHost: t\r\n\r\n"
        s = self.connect()
        s.sendall(b"GET /great/api/health HTTP/1.1\r\nHost: t\r\nContent-Length: %d\r\n\r\n%s" % (len(smuggled), smuggled))
        s.sendall(b"GET /great/after HTTP/1.1\r\nHost: t\r\nConnection: close\r\n\r\n")
        data = read_all(s)
        s.close()
        time.sleep(0.2)
        paths = [r["path"] for r in self.seen()]
        self.assertNotIn("/great/smuggled", paths)
        self.assertEqual(paths, ["/great/api/health", "/great/after"])
        self.assertTrue(all(r["xff"] == "127.0.0.1" for r in self.seen()))
        self.assertTrue(all(r["headers"].get("Connection") == "close" for r in self.seen()))
        self.assertEqual(data.count(b"HTTP/1.1 200"), 2)

    def test_chunked_body_on_get_is_never_a_second_request(self):
        smuggled = b"GET /great/smuggled HTTP/1.1\r\nHost: t\r\n\r\n"
        s = self.connect()
        s.sendall(b"GET /great/api/health HTTP/1.1\r\nHost: t\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
                  b"%x\r\n%s\r\n0\r\n\r\n" % (len(smuggled), smuggled))
        read_all(s)
        s.close()
        time.sleep(0.2)
        self.assertEqual([r["path"] for r in self.seen()], ["/great/api/health"])

    def test_ambiguous_or_invalid_framing_is_400_and_closed(self):
        cases = [
            b"Content-Length: 5\r\nTransfer-Encoding: chunked\r\n",
            b"Content-Length: 5\r\nContent-Length: 6\r\n",
            b"Content-Length: ${jndi:ldap://x/a}\r\n",
            b"Content-Length: -5\r\n",
            b"Content-Length: +5\r\n",
            b"Transfer-Encoding: gzip, chunked\r\n",
            b"Transfer-Encoding: xchunked\r\n",
        ]
        for headers in cases:
            s = self.connect()
            s.sendall(b"POST /great/upload HTTP/1.1\r\nHost: t\r\n" + headers + b"\r\nhello"
                      b"GET /great/smuggled HTTP/1.1\r\nHost: t\r\n\r\n")
            data = read_all(s)
            s.close()
            self.assertTrue(data.startswith(b"HTTP/1.1 400"), (headers, data))
            self.assertEqual(data.count(b"HTTP/1.1"), 1, headers)  # closed: nothing more is read
        time.sleep(0.2)
        self.assertEqual(self.seen(), [])
        # a malformed chunk is found while the body streams: the backend has the request's start and then an end of file
        s = self.connect()
        s.sendall(b"POST /great/upload HTTP/1.1\r\nHost: t\r\nTransfer-Encoding: chunked\r\n\r\nzz\r\nhello\r\n0\r\n\r\n"
                  b"GET /great/smuggled HTTP/1.1\r\nHost: t\r\n\r\n")
        data = read_all(s)
        s.close()
        self.assertTrue(data.startswith(b"HTTP/1.1 400"), data)
        self.assertEqual(data.count(b"HTTP/1.1"), 1)
        time.sleep(0.2)
        self.assertNotIn("/great/smuggled", [r["path"] for r in self.seen()])

    def test_identical_duplicate_content_length_is_accepted(self):
        s = self.connect()
        s.sendall(b"POST /great/upload HTTP/1.1\r\nHost: t\r\nContent-Length: 5\r\nContent-Length: 5\r\n"
                  b"Connection: close\r\n\r\nhello")
        data = read_all(s)
        s.close()
        self.assertTrue(data.startswith(b"HTTP/1.1 200"), data)
        self.assertIn(b'"length": 5', data)

    def test_uploads_arrive_intact(self):
        payload = bytes(range(256)) * (20 * 4096)  # 20 MB
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        conn.request("POST", "/great/upload", body=payload, headers={"Content-Type": "application/octet-stream"})
        res = conn.getresponse()
        self.assertEqual(json.loads(res.read()), {"length": len(payload), "sha": hashlib.sha256(payload).hexdigest()})
        # chunked from the client, in pieces of different sizes, on the same kept-alive connection
        pieces = [payload[:1000], payload[1000:300000], payload[300000:]]
        conn.request("POST", "/great/upload", body=iter(pieces), encode_chunked=True,
                     headers={"Transfer-Encoding": "chunked"})
        res = conn.getresponse()
        self.assertEqual(json.loads(res.read()), {"length": len(payload), "sha": hashlib.sha256(payload).hexdigest()})
        conn.close()

    def test_keep_alive_head_and_no_content(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("HEAD", "/great/x")
        res = conn.getresponse()
        self.assertEqual((res.status, res.getheader("Content-Length"), res.read()), (200, str(len(b"ok /great/x")), b""))
        conn.request("GET", "/great/nocontent")
        res = conn.getresponse()
        self.assertEqual((res.status, res.read()), (204, b""))
        conn.request("GET", "/great/y")
        self.assertEqual(conn.getresponse().read(), b"ok /great/y")
        conn.close()
        self.assertEqual(len(self.seen()), 3)

    # ------------------------------------------------------------ 3. a malformed request line

    def test_malformed_request_line_is_answered_400_and_logged(self):
        s = self.connect()
        s.sendall(b"GET / / HTTP/1.1\r\n\r\n")
        data = read_all(s)
        s.close()
        self.assertTrue(data.startswith(b"HTTP/1.1 400"), data)
        self.assertIn(" 400 ", self.gateway.log.getvalue())

    # ------------------------------------------------------------ 5. timeouts

    def test_idle_keep_alive_connection_is_closed(self):
        gw.KEEPALIVE_TIMEOUT = 1
        s = self.connect()
        s.sendall(b"GET /great/x HTTP/1.1\r\nHost: t\r\n\r\n")
        started = time.time()
        data = read_all(s, timeout=8)
        s.close()
        self.assertTrue(data.startswith(b"HTTP/1.1 200"))
        self.assertLess(time.time() - started, 6)  # closed by the gateway, not by our own timeout

    def test_slow_response_slow_upload_and_slow_reader_outlast_the_keep_alive_timeout(self):
        gw.KEEPALIVE_TIMEOUT = 1
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        conn.request("GET", "/great/slow?s=3")
        self.assertEqual(conn.getresponse().read(), b"ok /great/slow?s=3")
        # an upload that pauses longer than the keep-alive timeout
        def pausing():
            yield b"a" * 100000
            time.sleep(2.5)
            yield b"b" * 100000
        conn.request("POST", "/great/upload", body=pausing(), headers={"Content-Length": "200000"})
        self.assertEqual(json.loads(conn.getresponse().read())["length"], 200000)
        # a download whose reader pauses longer than the keep-alive timeout
        conn.request("GET", "/great/big?n={}".format(64 * 65536))
        res = conn.getresponse()
        first = res.read(65536)
        time.sleep(2.5)
        self.assertEqual(len(first) + len(res.read()), 64 * 65536)
        conn.close()

    # ------------------------------------------------------------ 6. a backend that answers before the body is sent

    def test_early_answer_to_a_large_upload_is_relayed(self):
        s = self.connect()
        size = 64 * 1024 * 1024
        s.sendall(b"POST /great/reject HTTP/1.1\r\nHost: t\r\nContent-Length: %d\r\n\r\n" % size)

        def send():
            try:
                for _ in range(size // 65536):
                    s.sendall(b"z" * 65536)
            except OSError:
                pass
        threading.Thread(target=send, daemon=True).start()
        data = b""
        s.settimeout(20)
        try:
            while b"too large" not in data:
                chunk = s.recv(65536)
                if not chunk:
                    break
                data += chunk
        except OSError:
            pass
        s.close()
        self.assertTrue(data.startswith(b"HTTP/1.1 413"), data[:200])

    # ------------------------------------------------------------ 7. redirects

    def test_auth_redirect_keeps_the_query(self):
        for path, location in (("/auth?next=/great/", "/auth/login?next=/great/"), ("/auth/", "/auth/login"),
                               ("/great?x=1", "/great/?x=1")):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            conn.request("GET", path)
            res = conn.getresponse()
            res.read()
            self.assertEqual((res.status, res.getheader("Location")), (302, location))
            conn.close()

    # ------------------------------------------------------------ 8. broken backend responses

    def test_broken_backend_responses_are_502(self):
        for response in (b"HTTP/1.1 200 " + b"x" * 70000 + b"\r\n\r\n", b"garbage\r\n\r\n", b""):
            raw = RawBackend(response)
            g = self.start_gateway(great=raw.port)
            conn = http.client.HTTPConnection("127.0.0.1", g.server_address[1], timeout=10)
            conn.request("GET", "/great/x")
            res = conn.getresponse()
            self.assertEqual(res.status, 502, response[:20])
            res.read()
            conn.close()
            raw.close()

    def test_truncated_backend_body_closes_the_client_connection(self):
        raw = RawBackend(b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n0123456789")
        g = self.start_gateway(great=raw.port)
        s = socket.create_connection(("127.0.0.1", g.server_address[1]), timeout=10)
        s.sendall(b"GET /great/x HTTP/1.1\r\nHost: t\r\n\r\n")
        started = time.time()
        data = read_all(s, timeout=8)
        s.close()
        self.assertTrue(data.endswith(b"\r\n\r\n0123456789"), data)
        self.assertLess(time.time() - started, 6)
        raw.close()

    # ------------------------------------------------------------ forwarded headers

    def test_forwarded_headers_cannot_be_forged(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", "/great/x", headers={"X-Forwarded-Host": "evil.example", "X-Forwarded-For": "",
                                                 "X-Forwarded-Server": "evil", "X-Remote-User": "root"})
        conn.getresponse().read()
        conn.request("GET", "/great/y", headers={"X-Forwarded-For": "10.0.0.1"})
        conn.getresponse().read()
        conn.close()
        first, second = self.seen()
        self.assertEqual(first["xfh"], ["127.0.0.1:{}".format(self.port)])
        self.assertEqual(first["xff"], "127.0.0.1")
        self.assertEqual(first["headers"].get("X-Forwarded-Server"), "test")
        self.assertNotIn("X-Remote-User", first["headers"])
        self.assertEqual(second["xff"], "10.0.0.1, 127.0.0.1")

    def test_a_clients_internal_signature_is_dropped(self):
        value = "1790000000." + "a" * 64  # the backends' calls to each other (auth/sessions.py)
        for name in ("X-Omics-Internal", "x-omics-internal"):
            for path in ("/", "/hub/api/jobs", "/genome-canvas/api/workspaces", "/great/x", "/workbench/x", "/auth/login", "/alphagenome/x"):
                conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
                conn.putrequest("GET", path)
                conn.putheader(name, value)
                conn.putheader(name, value)
                conn.putheader("X-Kept", "yes")
                conn.endheaders()
                conn.getresponse().read()
                conn.close()
        seen = [request for name in self.backends for request in self.seen(name)]
        self.assertEqual(len(seen), 14)
        for request in seen:
            self.assertEqual(request["headers"].get("X-Kept"), "yes")
            self.assertNotIn("x-omics-internal", [name.lower() for name in request["headers"]])

    def test_the_other_gateways_drop_it_too(self):
        apache = (APP.parent / "gateway" / "apache.conf.in").read_text()
        blocks = [block.split("</Location")[0] for block in apache.split("<Location")[1:] if not block.startswith("Module")]
        self.assertEqual(len(blocks), 6)
        for block in blocks:
            self.assertIn("RequestHeader unset X-Omics-Internal\n", block)
        import dev_gateway
        from urllib.parse import urlsplit
        target = urlsplit("http://127.0.0.1:{}".format(self.backends["hub"].server_address[1]))
        dev = http.server.ThreadingHTTPServer(("127.0.0.1", 0), dev_gateway.make_handler(target, target, target, target))
        threading.Thread(target=dev.serve_forever, args=(0.05,), daemon=True).start()
        self.extra.append(dev)
        conn = http.client.HTTPConnection("127.0.0.1", dev.server_address[1], timeout=10)
        conn.request("GET", "/hub/api/jobs", headers={"x-omics-internal": "1", "X-Kept": "yes"})
        conn.getresponse().read()
        conn.close()
        headers = {name.lower(): value for name, value in self.seen("hub")[0]["headers"].items()}
        self.assertEqual((headers.get("x-kept"), headers.get("x-omics-internal")), ("yes", None))


if __name__ == "__main__":
    unittest.main()
