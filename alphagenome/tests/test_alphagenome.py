"""AlphaGenome control (alphagenome/server.py, remote.sh) against a fake GPU server: a fake `ssh` on PATH answers the
remote.sh words from a state file and opens the "tunnel" as a local TCP forwarder to a fake Atlas."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

HERE = Path(__file__).resolve().parent
APP = HERE.parent

FAKE_SSH = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, socket, sys, threading, time
    d = os.environ["AGT"]; f = os.path.join(d, "remote.json")
    args = sys.argv[1:]
    st = json.load(open(f)) if os.path.exists(f) else {"on": False, "t": 0, "users": []}
    open(os.path.join(d, "calls.log"), "a").write(" ".join(args) + "\\n")
    if "-N" in args:
        lport = int(args[args.index("-L") + 1].split(":")[1]); rport = int(os.environ["FAKE_ATLAS_PORT"])
        srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", lport)); srv.listen(20)
        def pipe(a, b):
            try:
                while True:
                    x = a.recv(65536)
                    if not x: break
                    b.sendall(x)
            except OSError: pass
            for s in (a, b):
                try: s.shutdown(socket.SHUT_RDWR)
                except OSError: pass
        while True:
            c, _ = srv.accept(); u = socket.create_connection(("127.0.0.1", rport))
            threading.Thread(target=pipe, args=(c, u), daemon=True).start()
            threading.Thread(target=pipe, args=(u, c), daemon=True).start()
    word = args[-1]
    if word == "status":
        on = st["on"]; ready = on and time.time() - st["t"] > 1
        print(json.dumps({"host": "fake-gpu", "port": 8080, "running": on, "ready": ready, "starting": on and not ready,
            "services": {k: ("active" if on else "inactive") for k in ("worker0", "worker1", "ui", "proxy")},
            "gpus": [{"index": 0, "name": "NVIDIA L4", "used": 15000 if on else 0, "total": 23034, "util": 3}],
            "users": st["users"], "startLog": "", **st.get("extra", {})}))
    elif word == "start":
        st.update(on=True, t=time.time()); json.dump(st, open(f, "w")); print('{"started": true}')
    elif word in ("stop", "stop-force"):
        if st["users"] and word == "stop":
            print('{"stopped": false, "reason": "in use by batch job (someone)"}'); sys.exit(3)
        st["on"] = False; json.dump(st, open(f, "w")); print('{"stopped": true}')
''')


class Atlas(BaseHTTPRequestHandler):
    """Echoes what reached it: the path and whether Omics Studio's cookie or signature was passed on."""

    def do_GET(self):
        body = json.dumps({"path": self.path, "cookie": self.headers.get("Cookie"),
                           "internal": self.headers.get("X-Omics-Internal")}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_POST = do_GET

    def log_message(self, *args):
        pass


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class ControlServer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / "bin").mkdir()
        ssh = self.dir / "bin" / "ssh"
        ssh.write_text(FAKE_SSH)
        ssh.chmod(0o755)
        self.atlas = ThreadingHTTPServer(("127.0.0.1", 0), Atlas)
        Thread(target=self.atlas.serve_forever, daemon=True).start()
        self.port, tunnel = free_port(), free_port()
        env = dict(os.environ, AGT=str(self.dir), FAKE_ATLAS_PORT=str(self.atlas.server_address[1]),
                   PATH=str(self.dir / "bin") + os.pathsep + os.environ.get("PATH", ""), OMICS_CANVAS_AUTH="")
        self.proc = subprocess.Popen([sys.executable, "-B", str(APP / "server.py"), "--port", str(self.port),
                                      "--tunnel-port", str(tunnel), "--remote", "tester@fake-gpu",
                                      "--key", str(self.dir / "key"), "--state", str(self.dir / "state"),
                                      "--idle-minutes", "0", "--name", "TESTGPU"],
                                     env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     start_new_session=True)
        self.base = "http://127.0.0.1:{}".format(self.port)
        for _ in range(50):
            try:
                self.get("/alphagenome/health")
                break
            except OSError:
                time.sleep(0.1)

    def tearDown(self):
        os.killpg(self.proc.pid, 15)  # the server and its "tunnel"
        self.proc.wait(10)
        self.atlas.shutdown()
        self.atlas.server_close()
        self.tmp.cleanup()

    def get(self, path, headers=None):
        req = urllib.request.Request(self.base + path, headers=headers or {})
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read()

    def post(self, path, body=None):
        req = urllib.request.Request(self.base + path, data=json.dumps(body or {}).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def status(self):
        return json.loads(self.get("/alphagenome/studio-api/status")[1])

    def wait_for(self, check, seconds=20):
        deadline = time.time() + seconds
        while time.time() < deadline:
            s = self.status()
            if check(s):
                return s
            time.sleep(0.3)
        self.fail("timed out; last status {}".format(s))

    def test_start_serve_and_stop(self):
        s = self.wait_for(lambda s: s["checked"])
        self.assertEqual(s["phase"], "stopped")
        self.assertEqual(s["name"], "TESTGPU")
        # stopped: the Atlas's address leads to the control page, its API says how to start it
        req = urllib.request.Request(self.base + "/alphagenome/", headers={"Accept": "text/html"})
        opener = urllib.request.build_opener(type("NoRedirect", (urllib.request.HTTPRedirectHandler,),
                                                  {"redirect_request": lambda *a, **k: None}))
        with self.assertRaises(urllib.error.HTTPError) as cm:
            opener.open(req, timeout=10)
        self.assertEqual(cm.exception.code, 302)
        self.assertTrue(cm.exception.headers["Location"].endswith("/alphagenome/studio/"))
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.get("/alphagenome/api/predict")
        self.assertEqual(cm.exception.code, 503)

        code, out = self.post("/alphagenome/studio-api/start")
        self.assertEqual(code, 200, out)
        s = self.wait_for(lambda s: s["phase"] == "ready" and s["tunnel"])
        self.assertIsNotNone(s["startedAt"])

        # through the tunnel: the path stays (basePath /alphagenome), Omics Studio's cookie does not go along
        _, body = self.get("/alphagenome/api/genes?chrom=chr1", headers={"Cookie": "omics_canvas_session=secret",
                                                                               "X-Omics-Internal": "1.a"})
        echoed = json.loads(body)
        self.assertEqual(echoed["path"], "/alphagenome/api/genes?chrom=chr1")
        self.assertIsNone(echoed["cookie"])
        self.assertIsNone(echoed["internal"])
        self.assertTrue(self.status()["recentUsers"])

        code, out = self.post("/alphagenome/studio-api/stop")
        self.assertEqual(code, 200, out)
        s = self.wait_for(lambda s: s["phase"] == "stopped")
        self.assertFalse(s["tunnel"])
        self.assertIn("stopped", [e["what"] for e in s["events"]])

    def test_low_memory_warns_but_start_stays(self):
        gpus = [{"index": 0, "name": "NVIDIA L4", "used": 7483, "total": 23034, "util": 0, "own": 0, "free": 15083,
                 "others": [{"user": "root", "command": "dicom_flow.processing", "memory": 7440, "count": 12}]},
                {"index": 1, "name": "NVIDIA L4", "used": 19585, "total": 23034, "util": 93, "own": 0, "free": 2981,
                 "others": [{"user": "root", "command": "dicom_flow.inference.scripts.run", "memory": 19578, "count": 1}]}]
        (self.dir / "remote.json").write_text(json.dumps({"on": False, "t": 0, "users": [], "extra": {"gpus": gpus}}))
        s = self.wait_for(lambda s: s["checked"] and s["gpus"] and "others" in s["gpus"][0])
        self.assertEqual(s["phase"], "stopped")
        self.assertEqual(s["memoryNeedGb"], 4.0)
        self.assertEqual([g["low"] for g in s["gpus"]], [False, True])
        self.assertEqual(s["gpus"][1]["others"][0]["command"], "dicom_flow.inference.scripts.run")
        code, out = self.post("/alphagenome/studio-api/start")  # a warning, not a refusal
        self.assertEqual(code, 200, out)

    def test_busy_model_is_not_stopped(self):
        (self.dir / "remote.json").write_text(json.dumps({"on": True, "t": 0, "users": [{"what": "batch job (x)", "count": 1}]}))
        self.wait_for(lambda s: s["phase"] == "ready")
        code, out = self.post("/alphagenome/studio-api/stop")
        self.assertEqual(code, 409)
        self.assertIn("batch job", out["error"])
        code, out = self.post("/alphagenome/studio-api/stop", {"force": True})  # not an administrator
        self.assertEqual(code, 409)
        self.assertTrue(json.loads((self.dir / "remote.json").read_text())["on"])

    def test_only_the_restricted_key(self):
        self.wait_for(lambda s: s["checked"])
        calls = (self.dir / "calls.log").read_text()
        self.assertIn("IdentitiesOnly=yes", calls)
        self.assertIn("IdentityAgent=none", calls)
        self.assertIn("-i {}".format(self.dir / "key"), calls)

    def test_static_files_stay_in_web(self):
        code, body = self.get("/alphagenome/studio/")
        self.assertEqual(code, 200)
        self.assertIn(b"AlphaGenome", body)
        conn = socket.create_connection(("127.0.0.1", self.port))
        conn.sendall(b"GET /alphagenome/studio/../server.py HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        reply = b""
        while True:
            data = conn.recv(65536)
            if not data:
                break
            reply += data
        conn.close()
        self.assertTrue(reply.startswith(b"HTTP/1.1 404"), reply[:80])

    def raw(self, data):
        """Every byte the server sends back on one connection, until it closes it (or 5 s of silence)."""
        conn = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        conn.sendall(data)
        reply, closed = b"", False
        try:
            while True:
                chunk = conn.recv(65536)
                if not chunk:
                    closed = True
                    break
                reply += chunk
        except socket.timeout:
            pass
        conn.close()
        return reply, closed

    def test_unread_bodies_are_never_a_second_request(self):
        self.wait_for(lambda s: s["checked"])
        hidden = b"POST /alphagenome/studio-api/start HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n"
        for head in (b"GET /alphagenome/health HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n" % len(hidden),
                     b"GET /alphagenome/studio-api/status HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n" % len(hidden),
                     b"GET /elsewhere HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n" % len(hidden),
                     b"POST /alphagenome/api/predict HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n"):
            reply, closed = self.raw(head + hidden)
            self.assertTrue(closed, head)
            self.assertEqual(reply.count(b"HTTP/1.1 "), 1, reply)
            self.assertIn(b"Connection: close", reply)
        self.assertNotIn("start", (self.dir / "calls.log").read_text().split())
        # a body that was read keeps the connection open for the next request
        reply, closed = self.raw(b"POST /alphagenome/studio-api/nothing HTTP/1.1\r\nHost: x\r\nContent-Length: 2\r\n\r\n{}"
                                 b"GET /alphagenome/health HTTP/1.1\r\nHost: x\r\n\r\n")
        self.assertEqual(reply.count(b"HTTP/1.1 "), 2, reply)

    def test_bodies_that_are_not_objects(self):
        for body in (b"[]", b"5", b'"force"'):
            req = urllib.request.Request(self.base + "/alphagenome/studio-api/stop", data=body, method="POST",
                                         headers={"Content-Type": "application/json"})
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(req, timeout=20)
            self.assertEqual(cm.exception.code, 400, body)
        reply, _ = self.raw(b"POST /alphagenome/studio-api/stop HTTP/1.1\r\nHost: x\r\nContent-Length: -1\r\n\r\n")
        self.assertTrue(reply.startswith(b"HTTP/1.1 400"), reply[:80])


class FakeRemote:
    """remote.sh as the Controller sees it: "stopped", "starting" or "ready"."""

    target, local_port = "x@y", 1

    def __init__(self):
        self.state, self.calls, self.on_start = "stopped", [], "starting"

    def run(self, word, timeout=40):
        self.calls.append(word)
        if word == "status":
            on = self.state != "stopped"
            return 0, {"host": "gpu", "services": {"proxy": "active" if self.state == "ready" else "inactive"},
                       "running": on, "ready": self.state == "ready", "starting": self.state == "starting",
                       "gpus": [], "users": [], "startLog": ""}, ""
        if word == "start":
            self.state = self.on_start
            return 0, {"started": True}, ""
        self.state = "stopped"
        return 0, {"stopped": True}, ""

    def tunnel_alive(self):
        return self.state == "ready"

    def open_tunnel(self):
        return True

    def close_tunnel(self):
        pass


class StartedOutsideThePage(unittest.TestCase):
    """A page start is forgotten once AlphaGenome stops outside the page, so a later start by hand on the GPU server is
    never stopped for being idle; a page start still on its way is not taken for a stop."""

    def setUp(self):
        sys.path.insert(0, str(APP))
        import server
        self.server = server
        self.tmp = tempfile.TemporaryDirectory()
        self.saved_log, server.log = server.log, lambda *a: None
        self.remote = FakeRemote()
        self.ctl = server.Controller(self.remote, self.tmp.name, idle_minutes=60, name="GPU")

    def tearDown(self):
        self.server.log = self.saved_log
        self.tmp.cleanup()

    def tick(self):
        self.ctl.checked = 0  # ask the GPU server now
        self.ctl.tick()

    def test_stopped_by_hand_then_started_by_hand(self):
        self.tick()
        self.assertTrue(self.ctl.start({"user": "alice"})["ok"])
        self.assertEqual(self.ctl.phase(), "starting")
        self.tick()
        self.assertEqual(self.ctl.memory.get("startedBy"), "alice")  # starting is not stopped
        self.remote.state = "ready"
        self.tick()
        self.assertEqual(self.ctl.memory.get("startedBy"), "alice")
        self.remote.state = "stopped"  # stopped on the GPU server by hand, or a reboot
        self.tick()
        self.assertIsNone(self.ctl.memory.get("startedBy"))
        self.assertIsNone(self.ctl.memory.get("startedAt"))
        self.assertFalse(self.ctl.status(None)["fromPage"])
        self.remote.state = "ready"  # two hours later someone starts it by hand there
        self.ctl.memory["users"] = {}
        self.remote.calls.clear()
        self.tick()
        self.assertNotIn("stop", self.remote.calls)
        self.assertEqual(self.remote.state, "ready")

    def test_a_status_from_before_the_start_does_not_count(self):
        self.tick()
        asked = self.ctl.asked
        self.assertEqual(self.ctl.phase(), "stopped")
        self.remote.state = "ready"  # the page's start, while the last status still says stopped
        with self.ctl.lock:
            self.ctl.memory.update({"startedBy": "alice", "startedAt": asked + 1, "lastUsed": asked + 1})
        self.ctl.checked = time.time()  # no new status in this tick
        self.ctl.tick()
        self.assertEqual(self.ctl.memory.get("startedBy"), "alice")

    def test_page_start_is_still_stopped_when_idle(self):
        self.remote.on_start = "ready"
        self.tick()
        self.ctl.start({"user": "alice"})
        self.ctl.memory["lastUsed"] = self.ctl.memory["startedAt"] = time.time() - 2 * 3600
        self.tick()
        self.assertEqual(self.remote.state, "stopped")
        self.assertIn("stop", self.remote.calls)


class Problems(unittest.TestCase):
    """What the page is told when the GPUs lack memory, a worker ran out of it, or the start failed."""

    def setUp(self):
        sys.path.insert(0, str(APP))
        import server
        self.server = server
        self.tmp = tempfile.TemporaryDirectory()
        self.saved_log, server.log = server.log, lambda *a: None
        self.remote = FakeRemote()
        self.ctl = server.Controller(self.remote, self.tmp.name, idle_minutes=60, name="CHAMPAGNE", memory_gb=4)

    def tearDown(self):
        self.server.log = self.saved_log
        self.tmp.cleanup()

    GPUS = [{"index": 0, "name": "NVIDIA L4", "used": 9400, "total": 23034, "util": 5, "own": 1900, "free": 13600,
             "others": [{"user": "root", "command": "dicom_flow.processing", "memory": 7440, "count": 12}]},
            {"index": 1, "name": "NVIDIA L4", "used": 22900, "total": 23034, "util": 100, "own": 1900, "free": 70,
             "others": [{"user": "root", "command": "dicom_flow.inference.scripts.run", "memory": 19578, "count": 1}]}]

    def state(self, **extra):
        base = {"host": "gpu", "services": {"worker0": "active", "worker1": "active", "ui": "active", "proxy": "active"},
                "running": True, "ready": True, "starting": False, "gpus": self.GPUS, "users": [], "startLog": "",
                "serviceInfo": {}, "oom": [], "start": {"at": 1.0, "exit": 0, "ended": 2.0}}
        base.update(extra)
        self.ctl.remote_state = base
        return self.ctl.status({"user": "alice"})

    def test_memory_of_each_gpu(self):
        s = self.state()
        self.assertEqual([g["available"] for g in s["gpus"]], [15500, 1970])  # free + AlphaGenome's own
        self.assertEqual([g["low"] for g in s["gpus"]], [False, True])
        self.assertEqual(self.server.holders(s["gpus"][0]["others"]), "root: dicom_flow.processing ×12, 7.3 GB")
        self.ctl.memory_gb = 0  # no warning at all
        self.assertFalse(any(g["low"] for g in self.ctl.status(None)["gpus"]))

    def test_out_of_memory_names_the_physical_gpu_and_who_holds_it(self):
        oom = [{"service": "worker1", "gpu": 1, "count": 8, "first": 100.0, "last": 160.0,
                "line": "torch.OutOfMemoryError: CUDA out of memory. Tried to allocate 384.00 MiB. GPU 0 has ..."}]
        s = self.state(oom=oom, serviceInfo={"worker1": {"state": "active", "sub": "running", "gpu": 1}})
        self.assertEqual(s["phase"], "ready")
        self.assertEqual(len(s["oom"]), 1)
        self.assertEqual(s["oom"][0]["gpu"], 1)
        self.assertEqual(s["oom"][0]["label"], "GPU 1 worker")
        self.assertEqual(s["oom"][0]["others"][0]["command"], "dicom_flow.inference.scripts.run")
        self.assertEqual(s["oom"][0]["first"], 100.0)
        # a stopped AlphaGenome's old out-of-memory lines are history
        s = self.state(oom=oom, running=False, ready=False, start={"at": None, "exit": None, "ended": None})
        self.assertEqual((s["phase"], s["oom"]), ("stopped", []))

    def test_failed_start_in_words(self):
        info = {"worker0": {"state": "active", "sub": "running", "gpu": 0},
                "worker1": {"state": "activating", "sub": "auto-restart", "result": "exit-code", "restarts": 3,
                            "exitStatus": 1, "gpu": 1, "error": "torch.OutOfMemoryError: CUDA out of memory."},
                "ui": {"state": "active", "sub": "running"}, "proxy": {"state": "activating", "sub": "start"}}
        s = self.state(ready=False, serviceInfo=info,
                       start={"at": 1.0, "exit": 1, "ended": 190.0, "timedOut": 180, "hostChecks": None,
                              "lastLines": ["Waiting for both GPU workers and the web UI.... timed out after 180 seconds."]})
        self.assertEqual(s["phase"], "failed")
        self.assertIn("not ready 180 seconds after Start", s["failure"]["title"])
        details = " | ".join(s["failure"]["details"])
        self.assertIn("GPU 1 worker crashed and is being restarted; systemd restarted it 3 times", details)
        self.assertIn("torch.OutOfMemoryError", details)
        self.assertIn("The proxy is activating (start)", details)
        self.assertIn("GPU 1 had 1.9 GB free, held by root: dicom_flow.inference.scripts.run, 19.1 GB", details)
        self.assertIn("still running", details)
        self.assertEqual([p["service"] for p in s["problems"]], ["worker1"])
        # Start stays possible: a new start is sent to the GPU server
        self.assertTrue(self.ctl.start({"user": "bob"})["ok"])
        self.assertIn("start", self.remote.calls)

    def test_host_checks_and_other_exit_codes(self):
        s = self.state(ready=False, running=False, start={"at": 1.0, "exit": 1, "ended": 5.0, "timedOut": None,
                                                         "hostChecks": ["Python cannot be executed on gpu: /x/python"],
                                                         "lastLines": ["Host checks failed; startup did not proceed."]})
        self.assertEqual(s["phase"], "failed")
        self.assertIn("own checks failed on CHAMPAGNE", s["failure"]["title"])
        self.assertEqual(s["failure"]["details"], ["Python cannot be executed on gpu: /x/python"])
        s = self.state(ready=False, running=False, start={"at": 1.0, "exit": 7, "ended": 5.0, "timedOut": None,
                                                         "hostChecks": None, "lastLines": ["something broke"]})
        self.assertIn("exit code 7", s["failure"]["title"])
        self.assertIn("something broke", s["failure"]["details"])

    def test_a_failed_page_start_is_forgotten_when_nothing_runs(self):
        self.remote.state = "stopped"
        self.ctl.memory.update({"startedBy": "alice", "startedAt": 1.0, "lastUsed": 1.0})
        self.ctl.remote_state = {"running": False, "ready": False, "starting": False, "start": {"exit": 1}}
        self.ctl.asked = 2.0
        self.ctl.checked = time.time()
        self.ctl.tick()
        self.assertIsNone(self.ctl.memory.get("startedBy"))


FAKE_TOOLS = textwrap.dedent('''\
    #!/usr/bin/env python3
    # systemctl, nvidia-smi, journalctl, ps, curl and ss of a fake GPU server, from $FAKE_GPU (JSON)
    import json, os, sys, time
    d = json.load(open(os.environ["FAKE_GPU"]))
    tool, args = os.path.basename(sys.argv[0]), sys.argv[1:]
    unit = lambda u: u.replace(".service", "")
    if tool == "systemctl":
        if "is-active" in args:
            print(d["units"].get(unit(args[-1]), {}).get("ActiveState", "inactive"))
        elif "ControlGroup" in args:
            name = unit(args[-1])
            # the path leads from /sys/fs/cgroup to this test's folder
            print("/../../.." + os.path.join(os.environ["FAKE_DIR"], "cg", name) if name in d.get("pids", {}) else "")
        elif "show" in args:
            blocks = []
            for u in [a for a in args if a.endswith(".service")]:
                p = dict(d["units"].get(unit(u), {}))
                ago = p.pop("startedAgo", None)
                p["InactiveExitTimestampMonotonic"] = int((time.monotonic() - ago) * 1e6) if ago else 0
                blocks.append("\\n".join("{}={}".format(k, v) for k, v in p.items()))
            print("\\n\\n".join(blocks))
    elif tool == "nvidia-smi":
        print("\\n".join(d["apps"] if any(a.startswith("--query-compute-apps") for a in args) else d["gpus"]))
    elif tool == "journalctl":
        since = float(args[args.index("--since") + 1].lstrip("@"))
        for ago, text in d["journal"].get(unit(args[args.index("-u") + 1]), []):
            t = time.time() - ago
            if t >= since:
                print("%.6f fake-gpu run_worker.sh[200]: %s" % (t, text))
    elif tool == "ps":
        fmt = args[args.index("-eo") + 1]
        for pid, ppid, user, cmd in d["ps"]:
            print("%d %d %s %s" % (pid, ppid, user, cmd) if fmt.startswith("pid") else "%s %s" % (user, cmd))
    elif tool == "curl":
        print(json.dumps(d.get("ready")))
''')


class RemoteStatus(unittest.TestCase):
    """remote.sh itself (status, start, stop) on a fake GPU server: fake systemctl, nvidia-smi, journalctl, ps, curl,
    ss and a fake AlphaGenome folder."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        bin_dir = self.dir / "bin"
        bin_dir.mkdir()
        tool = bin_dir / "fake-tool"
        tool.write_text(FAKE_TOOLS)
        tool.chmod(0o755)
        for name in ("systemctl", "nvidia-smi", "journalctl", "ps", "curl", "ss"):
            (bin_dir / name).symlink_to(tool)
        deploy = self.dir / "ag" / "deploy"
        deploy.mkdir(parents=True)
        (deploy / "common.sh").write_text(textwrap.dedent('''\
            PUBLIC_HOST=127.0.0.1 PUBLIC_REST_PORT=18088 GPU0_REST_PORT=18080 GPU1_REST_PORT=18081
            GPU0_GRPC_PORT=50051 GPU1_GRPC_PORT=50052 ALPHAGENOME_HOSTNAME=fake-gpu
        '''))
        (deploy / "start.sh").write_text("echo Checking AlphaGenome runtime\necho 'Waiting.... timed out after 180 seconds.' >&2\n"
                                         "echo 'Startup diagnostics for fake-gpu:'\necho 'alphagenome-worker@1.service failed'\nexit 1\n")
        (deploy / "stop.sh").write_text("echo stopped\n")
        (self.dir / "run").mkdir()
        self.data = {
            "units": {
                "alphagenome-worker@0": {"ActiveState": "active", "SubState": "running", "Result": "success",
                                         "NRestarts": 0, "ExecMainStatus": 0, "startedAgo": 120},
                "alphagenome-worker@1": {"ActiveState": "activating", "SubState": "auto-restart", "Result": "exit-code",
                                         "NRestarts": 2, "ExecMainStatus": 1, "startedAgo": 120},
                "alphagenome-ui": {"ActiveState": "active", "SubState": "running", "startedAgo": 120},
                "alphagenome-proxy": {"ActiveState": "active", "SubState": "running", "startedAgo": 120},
                "alphagenome-chrombpnet": {"ActiveState": "inactive", "SubState": "dead"},
            },
            "pids": {"alphagenome-worker@0": [100, 101], "alphagenome-worker@1": [200]},
            "gpus": ["0, NVIDIA L4, 9400, 23034, 5, GPU-aaa, 13600", "1, NVIDIA L4, 22900, 23034, 100, GPU-bbb, 70"],
            "apps": ["GPU-aaa, 101, 1900", "GPU-aaa, 301, 620", "GPU-aaa, 302, 620",
                     "GPU-bbb, 200, 1900", "GPU-bbb, 400, 19578", "GPU-bbb, 999, 300"],
            "ps": [[100, 1, "quanyiz", "bash run_worker.sh 0"], [101, 100, "quanyiz", "python -m alphagenome_pytorch.serve"],
                   [200, 1, "quanyiz", "python -m alphagenome_pytorch.serve"],
                   [299, 1, "root", "python3 -m dicom_flow.processing.scripts.dicom_processing"],
                   [301, 299, "root", "/usr/local/bin/python3 -c from multiprocessing.spawn import spawn_main; spawn_main(tracker_fd=6) --multiprocessing-fork"],
                   [302, 299, "root", "/usr/local/bin/python3 -c from multiprocessing.spawn import spawn_main; spawn_main(tracker_fd=7) --multiprocessing-fork"],
                   [400, 1, "root", "python3 -W ignore -m dicom_flow.inference.scripts.run"]],
            "journal": {
                "alphagenome-worker@1": [
                    [3600, "torch.OutOfMemoryError: CUDA out of memory (an older run: not counted)"],
                    [100, "INFO alphagenome_pytorch.extensions.serving.cli - REST ready"],
                    [90, "[W1228 22:38:48 CUDACachingAllocator.cpp:508] expandable_segments: memory mapping failed with OOM on device 0"],
                    [80, "torch.OutOfMemoryError: CUDA out of memory. Tried to allocate 384.00 MiB. GPU 0 has a total capacity of 22.04 GiB"],
                ],
                "alphagenome-worker@0": [[100, "INFO alphagenome_pytorch.extensions.serving.cli - REST ready"]],
            },
            "ready": {"ready": False, "healthy": 1},
        }
        self.write()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self):
        (self.dir / "gpu.json").write_text(json.dumps(self.data))
        for unit, pids in self.data["pids"].items():
            folder = self.dir / "cg" / unit
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "cgroup.procs").write_text("".join("{}\n".format(p) for p in pids))

    def remote(self, word):
        env = dict(os.environ, PATH=str(self.dir / "bin") + os.pathsep + os.environ.get("PATH", ""),
                   ALPHAGENOME_ROOT=str(self.dir / "ag"), XDG_RUNTIME_DIR=str(self.dir / "run"),
                   FAKE_GPU=str(self.dir / "gpu.json"), FAKE_DIR=str(self.dir), SSH_ORIGINAL_COMMAND=word)
        env.pop("SSH_ORIGINAL_COMMAND" if word is None else "", None)
        p = subprocess.run(["bash", str(APP / "remote.sh")], env=env, capture_output=True, text=True, timeout=60)
        return p.returncode, p.stdout, p.stderr

    def status(self):
        code, out, err = self.remote("status")
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def test_status_names_who_holds_each_gpu_and_what_went_wrong(self):
        s = self.status()
        g0, g1 = s["gpus"]
        self.assertEqual((g0["free"], g0["own"], g1["own"]), (13600, 1900, 1900))
        self.assertEqual(g0["others"], [{"user": "root", "command": "dicom_flow.processing.scripts.dicom_processing",
                                         "memory": 1240, "count": 2}])  # multiprocessing workers: their parent's name
        self.assertEqual(g1["others"][0], {"user": "root", "command": "dicom_flow.inference.scripts.run",
                                           "memory": 19578, "count": 1})
        self.assertEqual(g1["others"][1]["user"], "another account")  # a process ps does not show
        # AlphaGenome's own processes are never listed as others
        self.assertNotIn("alphagenome_pytorch.serve", json.dumps(s["gpus"]))
        # out of memory since the current start only, on the worker's physical GPU
        self.assertEqual(len(s["oom"]), 1)
        oom = s["oom"][0]
        self.assertEqual((oom["service"], oom["gpu"], oom["count"]), ("worker1", 1, 2))
        self.assertLess(oom["first"], oom["last"])
        self.assertIn("Tried to allocate 384.00 MiB", oom["line"])
        w1 = s["serviceInfo"]["worker1"]
        self.assertEqual((w1["sub"], w1["restarts"], w1["gpu"]), ("auto-restart", 2, 1))
        self.assertTrue(w1["error"].startswith("torch.OutOfMemoryError: CUDA out of memory. Tried"))
        self.assertNotIn("error", s["serviceInfo"]["worker0"])
        self.assertAlmostEqual(s["serviceInfo"]["worker0"]["since"], time.time() - 120, delta=5)
        self.assertNotIn("since", s["serviceInfo"]["chrombpnet"])
        self.assertEqual(s["start"], {"at": None, "exit": None, "ended": None})
        self.assertFalse(s["ready"])

    def test_a_failed_start_keeps_its_exit_code_and_key_lines_until_a_stop(self):
        code, out, err = self.remote("start")
        self.assertEqual((code, json.loads(out)), (0, {"started": True}), err)
        exit_file = self.dir / "run" / "alphagenome-omics-studio-start.exit"
        for _ in range(100):
            if exit_file.exists() and exit_file.read_text().strip():
                break
            time.sleep(0.1)
        start = self.status()["start"]
        self.assertEqual(start["exit"], 1)
        self.assertEqual(start["timedOut"], 180)
        self.assertIsNone(start["hostChecks"])
        self.assertIsNotNone(start["at"])
        self.assertIn("timed out after 180 seconds", start["lastLines"][-1])
        self.assertNotIn("alphagenome-worker@1.service failed", start["lastLines"])  # the diagnostics are left out
        for unit in self.data["units"].values():  # nothing uses the model: stop goes ahead
            unit.update(ActiveState="inactive")
        self.write()
        code, out, err = self.remote("stop")
        self.assertEqual(code, 0, err + out)
        self.assertFalse(exit_file.exists())
        self.assertIsNone(self.status()["start"]["exit"])


class NotSetUp(unittest.TestCase):
    def test_no_gpu_server(self):
        port = free_port()
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.Popen([sys.executable, "-B", str(APP / "server.py"), "--port", str(port), "--remote", "",
                                     "--tunnel-port", str(free_port()), "--state", tmp],
                                    env=dict(os.environ, OMICS_CANVAS_AUTH="", VIZHUB_ALPHAGENOME_SSH=""),
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                for _ in range(50):
                    try:
                        with urllib.request.urlopen("http://127.0.0.1:{}/alphagenome/studio-api/status".format(port),
                                                    timeout=5) as r:
                            s = json.loads(r.read())
                        if s["checked"]:
                            break
                    except OSError:
                        pass
                    time.sleep(0.1)
                self.assertEqual(s["phase"], "unknown")
                self.assertIn("not set up", s["error"])
            finally:
                proc.terminate()
                proc.wait(10)


class SignIn(unittest.TestCase):
    def test_calls_from_this_machine_need_a_signature(self):
        port = free_port()
        with tempfile.TemporaryDirectory() as tmp:
            auth = os.path.join(tmp, "auth")
            proc = subprocess.Popen([sys.executable, "-B", str(APP / "server.py"), "--port", str(port), "--remote", "",
                                     "--tunnel-port", str(free_port()), "--state", tmp],
                                    env=dict(os.environ, OMICS_CANVAS_AUTH=auth, VIZHUB_ALPHAGENOME_SSH=""),
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            def ask(path, data=None, headers=None):
                request = urllib.request.Request("http://127.0.0.1:{}/alphagenome/{}".format(port, path), data=data, headers=headers or {})
                try:
                    with urllib.request.urlopen(request, timeout=5) as response:
                        return response.status
                except urllib.error.HTTPError as error:
                    return error.code

            try:
                for _ in range(100):
                    try:
                        self.assertEqual(ask("health"), 200)
                        break
                    except OSError:
                        time.sleep(0.1)
                self.assertEqual(ask("studio-api/status"), 401)
                self.assertEqual(ask("studio-api/stop", b"{}"), 401)
                command = [sys.executable, "-B", str(APP.parent / "auth" / "sessions.py"), "internal-header"]
                sign = lambda service: dict([subprocess.run(command + [service, auth], stdout=subprocess.PIPE, timeout=30,
                                                            universal_newlines=True).stdout.strip().split(": ")])
                signed = sign("alphagenome")
                for other in ("genome-canvas", "hub", "great"):  # the server named itself: other services' do not count
                    self.assertEqual(ask("studio-api/status", headers=sign(other)), 401)
                    self.assertEqual(ask("studio-api/stop", b"{}", sign(other)), 401)
                self.assertEqual(ask("studio-api/status", headers=signed), 200)
                self.assertEqual(ask("studio-api/status", headers=dict(signed, **{"X-Forwarded-For": "10.0.0.8"})), 401)
            finally:
                proc.terminate()
                proc.wait(10)


class RemoteScript(unittest.TestCase):
    def test_refuses_other_commands(self):
        for word in ("bash", "status; id", "rm -rf /", "stop-force x"):
            p = subprocess.run(["bash", str(APP / "remote.sh")], env=dict(os.environ, SSH_ORIGINAL_COMMAND=word),
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 2, word)
            self.assertIn("refused", p.stderr)


class Activity(unittest.TestCase):
    def test_predictions_count_as_use(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        import server

        for path in ("/alphagenome/ui-api/predict_tracks", "/alphagenome/api/predict", "/alphagenome/ui-api/chrombpnet/predict"):
            self.assertTrue(server.ACTIVITY.match(path), path)
        # the pages' polls do not keep the GPUs busy
        for path in ("/alphagenome/api/health", "/alphagenome/ui-api/chrombpnet/models", "/alphagenome/ui-api/custom-tracks"):
            self.assertFalse(server.ACTIVITY.match(path), path)


if __name__ == "__main__":
    unittest.main()
