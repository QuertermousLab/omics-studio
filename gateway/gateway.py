#!/usr/bin/env python3
"""The Omics Studio gateway in Python (standard library only): one address for every module, with the routes of
gateway/apache.conf.in, for servers without Apache (THOR's apache2 package was removed on 2026-11-12).

  python3 gateway/gateway.py --listen 0.0.0.0 --port 8892 --hub 8893 --canvas 8000 --great 8894 --auth 8895 \
      --workbench 8896 --alphagenome 8897 [--jupyter 8891] [--log gateway/logs/access.log]

Routes (as apache.conf): slashless entry points redirect (/great -> /great/, /auth -> /auth/login); / and /hub/,
/spatial/, /single-cell/, /crispr/ -> hub; /genome-canvas/ -> Genome Canvas (prefix stripped, X-Forwarded-Prefix);
/auth/ /admin/ -> sign-in; /great/ -> GREAT; /workbench/ -> Omics Workbench; /alphagenome/ -> AlphaGenome; everything else -> JupyterLab (with
WebSocket upgrades), or 404 without it. Like mod_proxy it keeps Host, adds X-Forwarded-For / -Host / -Server (the
backends never take a request with it for one of their own internal calls) and drops X-Remote-User and X-Omics-Internal
(the signature of those calls, auth/sessions.py). Bodies are streamed both ways, so large downloads and uploads do not
sit in memory.
"""

import argparse
import http.client
import io
import os
import re
import select
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers", "transfer-encoding", "upgrade",
       "proxy-connection"}
# requests left out of the access log: the lab dashboard (10.130.73.73) checks the site every few seconds
QUIET_AGENTS = {"LabDashboard"}
SLASHLESS = re.compile(r"^/(hub|spatial|single-cell|crispr|genome-canvas|great|admin|workbench|alphagenome)$")
CHUNK = 256 * 1024
TIMEOUT = 600  # ProxyTimeout 600
# how long a connection may wait for its next request and take to send that request's headers (Apache: KeepAliveTimeout
# 5); while a body or a response is under way, the client's socket has TIMEOUT instead
KEEPALIVE_TIMEOUT = 15


class BadRequest(Exception):
    """A request whose body cannot be read unambiguously: answered 400 and the connection closed."""


class ClientGone(Exception):
    """The client stopped sending its request body (closed, reset or silent for TIMEOUT)."""


class Replay(io.RawIOBase):
    """Bytes already received from a socket followed by the rest of its stream; as http.client.HTTPResponse's socket
    (makefile) it reads a response whose head has been read by hand."""

    def __init__(self, data, sock):
        self.data, self.sock = data, sock

    def readable(self):
        return True

    def readinto(self, buffer):
        if self.data:
            n = min(len(buffer), len(self.data))
            buffer[:n] = self.data[:n]
            self.data = self.data[n:]
            return n
        return self.sock.recv_into(buffer)

    def makefile(self, *args, **kwargs):
        return io.BufferedReader(self)


class Gateway(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "OmicsStudioGateway/1.0"

    def route(self):
        """(port, upstream path, extra headers, JupyterLab?) or None (404)."""
        path = self.path.split("?", 1)[0]
        ports = self.server.ports
        if path == "/" or path.startswith(("/hub/", "/spatial/", "/single-cell/", "/crispr/")):
            return ports["hub"], self.path, {}, False
        if path.startswith("/genome-canvas/"):
            return ports["canvas"], self.path[len("/genome-canvas"):] or "/", {"X-Forwarded-Prefix": "/genome-canvas"}, False
        if path.startswith(("/auth/", "/admin/")):
            return ports["auth"], self.path, {}, False
        if path.startswith("/great/"):
            return ports["great"], self.path, {}, False
        if path.startswith("/workbench/"):
            return ports["workbench"], self.path, {}, False
        if path.startswith("/alphagenome/") and ports.get("alphagenome"):
            return ports["alphagenome"], self.path, {}, False
        if ports.get("jupyter"):
            return ports["jupyter"], self.path, {}, True
        return None

    def client_ip(self):
        return self.client_address[0]

    def handle_one_request(self):
        # the next request (its line and headers) must arrive within KEEPALIVE_TIMEOUT: idle and dead connections are
        # closed instead of holding a thread and a file descriptor for ever
        self.connection.settimeout(KEEPALIVE_TIMEOUT)
        super().handle_one_request()

    def handle_one(self):
        # bodies, responses and WebSocket traffic: no socket operation on the client may stall longer than TIMEOUT
        self.connection.settimeout(TIMEOUT)
        path = self.path.split("?", 1)[0]
        if SLASHLESS.match(path):
            return self.redirect(path + "/" + (self.path[len(path):] or ""))
        if path in ("/auth", "/auth/"):
            return self.redirect("/auth/login" + self.path[len(path):])  # the query stays (mod_rewrite keeps it)
        target = self.route()
        if target is None:
            return self.simple(404, "Not found")
        port, upstream_path, extra, jupyter = target
        headers = []
        forwarded = None
        for k, v in self.headers.items():
            lk = k.lower()
            if lk in HOP or lk in ("x-remote-user", "x-omics-internal", "x-forwarded-prefix", "x-forwarded-host",
                                   "x-forwarded-server", "content-length"):
                continue
            if lk == "x-forwarded-for":
                forwarded = v
                continue
            headers.append((k, v))
        headers.append(("X-Forwarded-For", "{}, {}".format(forwarded, self.client_ip()) if forwarded else self.client_ip()))
        headers.append(("X-Forwarded-Host", self.headers.get("Host", "")))
        headers.append(("X-Forwarded-Server", self.server.server_name_))
        for k, v in extra.items():
            headers.append((k, v))
        # WebSocket upgrades go to JupyterLab only (apache.conf.in's rewrite still matches any path: see AGENTS.md) and only as a plain GET handshake; anywhere else
        # Upgrade is dropped (a hop-by-hop header) and the request is proxied like any other
        if (jupyter and self.command == "GET" and (self.headers.get("Upgrade") or "").lower() == "websocket"
                and "Content-Length" not in self.headers and "Transfer-Encoding" not in self.headers):
            return self.tunnel(port, upstream_path, headers)
        self.proxy(port, upstream_path, headers)

    # ---------------------------------------------------------------- plain HTTP

    def read_client(self, size=None):
        """size bytes of the request body, or one line (size None); ClientGone if the client closes or stalls."""
        try:
            data = self.rfile.readline(65537) if size is None else self.rfile.read(size)
        except OSError:
            raise ClientGone()
        if not data or (size is not None and len(data) < size):
            raise ClientGone()
        if size is None and not data.endswith(b"\n"):
            raise BadRequest("line too long in the chunked body")
        return data

    def request_body(self):
        """(a generator of the request body, its length; None if chunked), or (None, 0) without a body. BadRequest
        if the body's length is ambiguous or invalid: the backend and the gateway must never disagree on where it ends."""
        lengths = self.headers.get_all("Content-Length") or []
        codings = self.headers.get_all("Transfer-Encoding") or []
        if codings:
            if lengths:
                raise BadRequest("both Content-Length and Transfer-Encoding")
            if [c.strip().lower() for c in ",".join(codings).split(",")] != ["chunked"]:
                raise BadRequest("unsupported Transfer-Encoding")
            def chunked():
                while True:
                    size = self.read_client().split(b";")[0].strip()
                    if not re.fullmatch(rb"[0-9A-Fa-f]{1,15}", size):
                        raise BadRequest("invalid chunk size")
                    remaining = int(size, 16)
                    if remaining == 0:
                        while self.read_client() not in (b"\r\n", b"\n"):
                            pass  # trailers (dropped)
                        return
                    while remaining > 0:
                        data = self.read_client(min(CHUNK, remaining))
                        remaining -= len(data)
                        yield data
                    if self.read_client() not in (b"\r\n", b"\n"):
                        raise BadRequest("invalid chunk")
            return chunked(), None
        if lengths:
            values = {v.strip() for v in lengths}
            value = values.pop()
            if values or not re.fullmatch(r"[0-9]{1,18}", value):
                raise BadRequest("invalid Content-Length")
            total = remaining = int(value)
            def fixed():
                nonlocal remaining
                while remaining > 0:
                    data = self.read_client(min(CHUNK, remaining))
                    remaining -= len(data)
                    yield data
            return fixed(), total
        return None, 0

    def proxy(self, port, path, headers):
        try:
            body, length = self.request_body()
        except BadRequest as error:
            self.close_connection = True  # where its body ends, and the next request starts, is unknown
            return self.simple(400, "Bad request: {}".format(error))
        complete = body is None  # the whole request body has been read from the client
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=TIMEOUT)
        try:
            try:
                conn.putrequest(self.command, path, skip_host=True, skip_accept_encoding=True)
                for k, v in headers:
                    conn.putheader(k, v)
                # one backend connection per request, closed after it: whatever a backend leaves unread of a body is
                # never taken for another request (one with headers the gateway has not checked)
                conn.putheader("Connection", "close")
                if body is not None and length is None:
                    conn.putheader("Transfer-Encoding", "chunked")
                elif length:
                    conn.putheader("Content-Length", str(length))
            except (http.client.HTTPException, ValueError) as error:
                return self.simple(400, "Bad request: {}".format(error))
            try:
                conn.endheaders()
            except OSError as error:
                return self.simple(502, "The service behind {} is not answering ({})".format(path.split("?")[0], error))
            if body is not None:
                try:
                    for piece in body:
                        try:
                            conn.send(b"%x\r\n%s\r\n" % (len(piece), piece) if length is None else piece)
                        except OSError:
                            break  # the backend stopped reading (it may have answered already: a 413, a 401)
                    else:
                        complete = True
                        if length is None:
                            conn.send(b"0\r\n\r\n")
                except BadRequest as error:
                    return self.simple(400, "Bad request: {}".format(error))
                except ClientGone:
                    return
                except OSError:
                    pass  # the end of a chunked body could not be sent: the backend's answer is read below
            try:
                res = conn.getresponse()
            except (OSError, http.client.HTTPException) as error:
                return self.simple(502, "The service behind {} is not answering ({})".format(path.split("?")[0], error))
            self.relay(res)
        finally:
            conn.close()
            if not complete:
                self.close_connection = True  # the rest of the body would be read as the next request

    def relay(self, res):
        """Send the backend's response res to the client, its body streamed."""
        try:
            self.send_response_only(res.status, res.reason)
            self.send_header("Date", self.date_time_string())
            known = res.getheader("Content-Length")
            for k, v in res.getheaders():
                if k.lower() in HOP or k.lower() in ("content-length", "date", "server"):
                    continue
                self.send_header(k, v)
            no_body = self.command == "HEAD" or res.status in (204, 304) or 100 <= res.status < 200
            if known is not None:
                self.send_header("Content-Length", known)
            elif not no_body:
                self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self.log_request(res.status, known or "-")
            if no_body:
                return
            sent = 0
            while True:
                data = res.read1(CHUNK) if hasattr(res, "read1") else res.read(CHUNK)
                if not data:
                    break
                sent += len(data)
                if known is None:
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
                else:
                    self.wfile.write(data)
            if known is None:
                self.wfile.write(b"0\r\n\r\n")
            elif str(sent) != known.strip():
                self.close_connection = True  # the backend ended early: the client must not wait for the rest
        except (OSError, http.client.HTTPException):
            self.close_connection = True  # the response has started: closing is the only way to tell the client

    # ---------------------------------------------------------------- WebSocket (JupyterLab kernels and terminals)

    def tunnel(self, port, path, headers):
        """A WebSocket handshake to JupyterLab: bytes are relayed both ways only once JupyterLab has answered 101;
        any other answer is relayed as one response and both connections closed."""
        self.close_connection = True
        try:
            upstream = socket.create_connection(("127.0.0.1", port), timeout=30)
        except OSError as error:
            return self.simple(502, "The service is not answering ({})".format(error))
        try:
            lines = ["{} {} HTTP/1.1".format(self.command, path)] + ["{}: {}".format(k, v) for k, v in headers]
            lines += ["Connection: Upgrade", "Upgrade: websocket", "", ""]
            try:
                upstream.sendall("\r\n".join(lines).encode("latin-1"))
                head = b""
                while b"\r\n\r\n" not in head:
                    if len(head) > 65536:
                        raise OSError("response head too long")
                    data = upstream.recv(CHUNK)
                    if not data:
                        raise OSError("connection closed")
                    head += data
            except OSError as error:
                return self.simple(502, "The service is not answering ({})".format(error))
            status = head.split(b"\r\n", 1)[0].split(None, 2)
            if len(status) < 2 or status[1] != b"101":
                upstream.settimeout(TIMEOUT)
                res = http.client.HTTPResponse(Replay(head, upstream), method=self.command)
                try:
                    res.begin()
                except (OSError, http.client.HTTPException) as error:
                    return self.simple(502, "The service is not answering ({})".format(error))
                return self.relay(res)
            upstream.settimeout(None)
            client = self.connection
            client.sendall(head)  # the 101 and whatever JupyterLab sent right after it
            self.log_request(101, "-")
            sockets = [client, upstream]
            while True:
                readable, _, broken = select.select(sockets, [], sockets, 3600)
                if broken or not readable:
                    break
                for s in readable:
                    data = s.recv(CHUNK)
                    if not data:
                        return
                    (upstream if s is client else client).sendall(data)
        except OSError:
            pass
        finally:
            upstream.close()

    # ---------------------------------------------------------------- small answers and logging

    def redirect(self, location):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def simple(self, status, text):
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def log_request(self, code="-", size="-"):
        log = self.server.log
        if log is None:
            return
        headers = getattr(self, "headers", None)  # not there yet when the request line itself is malformed
        agent = headers.get("User-Agent", "") if headers else ""
        if agent in QUIET_AGENTS:
            return  # monitors that ask every few seconds (as apache.conf.in: SetEnvIf ... quiet)
        line = '{} - - [{}] "{}" {} {} "{}" "{}"\n'.format(
            self.client_ip(), time.strftime("%d/%b/%Y:%H:%M:%S %z"), getattr(self, "requestline", ""), code, size,
            headers.get("Referer", "-") if headers else "-", headers.get("User-Agent", "-") if headers else "-")
        with self.server.log_lock:
            log.write(line)
            log.flush()

    def log_message(self, fmt, *args):
        pass

    def log_error(self, fmt, *args):
        if fmt.startswith("Request timed out"):
            return  # an idle keep-alive connection closed after KEEPALIVE_TIMEOUT: routine
        print("{} {}".format(self.client_ip(), fmt % args), file=sys.stderr, flush=True)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = handle_one


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError, socket.timeout)):
            return
        super().handle_error(request, client_address)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--listen", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8892)
    ap.add_argument("--server-name", default=socket.gethostname())
    for name, port in (("hub", 8893), ("canvas", 8000), ("great", 8894), ("auth", 8895), ("workbench", 8896), ("alphagenome", 8897)):
        ap.add_argument("--" + name, type=int, default=port)
    ap.add_argument("--jupyter", type=int, default=0, help="JupyterLab's port (0: none)")
    ap.add_argument("--log", default="", help="access log (combined format)")
    a = ap.parse_args()
    server = Server((a.listen, a.port), Gateway)
    server.ports = {"hub": a.hub, "canvas": a.canvas, "great": a.great, "auth": a.auth, "workbench": a.workbench,
                    "alphagenome": a.alphagenome, "jupyter": a.jupyter}
    server.server_name_ = a.server_name
    server.log_lock = threading.Lock()
    server.log = None
    if a.log:
        os.makedirs(os.path.dirname(os.path.abspath(a.log)), exist_ok=True)
        server.log = open(a.log, "a", buffering=1)
    print("Omics Studio gateway on {}:{} -> hub {hub}, canvas {canvas}, great {great}, auth {auth}, workbench {workbench}, alphagenome {alphagenome}, jupyter {jupyter}".format(
        a.listen, a.port, **server.ports), flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
