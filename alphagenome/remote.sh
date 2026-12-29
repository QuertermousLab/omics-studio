#!/usr/bin/env bash
# Omics Studio's control of AlphaGenome on its GPU server (FREYA), run there by Omics Studio's restricted key.
#
# The key's line in the GPU server's ~/.ssh/authorized_keys forces this script and allows nothing else (no shell, no
# terminal) apart from forwarding to AlphaGenome's proxy port:
#   restrict,port-forwarding,permitopen="127.0.0.1:8080",command="/home/quanyiz/.local/lib/omics-studio/remote.sh" ssh-ed25519 …
# The command asked for arrives in SSH_ORIGINAL_COMMAND (or as the first argument when run by hand):
#   status       JSON: the services, readiness, GPU memory and the other programs holding it, other users of the model
#                (batch jobs), CUDA out-of-memory lines and errors the services logged since they started, and how the
#                last start from the page ended (its exit code and the key lines of its log)
#   start        start everything (deploy/start.sh) in the background and return at once; repeated starts are harmless
#   stop         stop and free the GPUs, unless batch jobs or other programs are using the model (exit 3)
#   stop-force   stop even then (administrators, after a confirmation on the page)
#   restart-web  restart AlphaGenome Atlas and the proxy (after the pages or proxy.py changed), when they run and
#                nothing else uses the model; the GPU workers keep running
# The GPU server runs a copy in the account's home (writable only by its owner), not in AlphaGenome's folder (writable by
# everyone): copy this file there after changing it (alphagenome/README.md).
set -euo pipefail

ROOT="${ALPHAGENOME_ROOT:-${HOME}/baldar/alphagenome}"
request="${SSH_ORIGINAL_COMMAND:-${1:-status}}"
case "${request}" in
  status|start|stop|stop-force|restart-web) ;;
  *) echo "refused: ${request}" >&2; exit 2 ;;
esac

# AlphaGenome's settings: the proxy port of this host, Python and the GPU ports (config.env + hosts/<host>.env)
# shellcheck source=/dev/null
source "${ROOT}/deploy/common.sh"
# ChromBPNet's worker (where its environment exists) is one of AlphaGenome's own services: its polls of the proxy
# are not someone using the model
services=(alphagenome-worker@0.service alphagenome-worker@1.service alphagenome-ui.service alphagenome-proxy.service
  alphagenome-chrombpnet.service)
log_dir="${ROOT}/deploy/logs/${ALPHAGENOME_HOSTNAME}"
start_log="${log_dir}/omics-studio-start.log"
# the page's start: the PID of its detached start.sh (the file's time is when it began) and, once start.sh has ended,
# its exit code (in the runtime folder, writable only by this account; a stop removes both)
start_pid="${XDG_RUNTIME_DIR:-/tmp}/alphagenome-omics-studio-start.pid"
start_exit="${XDG_RUNTIME_DIR:-/tmp}/alphagenome-omics-studio-start.exit"
export SYSTEMD_PAGER="" XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

starting() {
  [[ -r "${start_pid}" ]] && kill -0 "$(<"${start_pid}")" 2>/dev/null
}

# The processes of AlphaGenome's own services, one "PID unit" line each (from their control groups)
own_pids() {
  local s cg d
  for s in "${services[@]}"; do
    cg="$(systemctl --user show -p ControlGroup --value "${s}" 2>/dev/null || true)"
    [[ -n "${cg}" ]] || continue
    for d in "/sys/fs/cgroup${cg}" "/sys/fs/cgroup/systemd${cg}"; do
      if [[ -r "${d}/cgroup.procs" ]]; then
        sed "s/\$/ ${s}/" "${d}/cgroup.procs"
        break
      fi
    done
  done
  return 0
}

# Programs other than AlphaGenome's own services that use the model: batch SNP predictions and other clients connected
# to the proxy or the workers (other accounts' connections show no process; ours show their name). The SSH tunnel's
# connections (sshd: people using the pages) and the services' own connections are not counted.
users_of_model() {
  local ports="(dport = :${PUBLIC_REST_PORT} or dport = :${GPU0_REST_PORT} or dport = :${GPU1_REST_PORT} or dport = :${GPU0_GRPC_PORT} or dport = :${GPU1_GRPC_PORT})"
  local own
  own=" $(own_pids | cut -d' ' -f1 | tr '\n' ' ')"
  ss -Htnp state established "${ports}" 2>/dev/null | while read -r _ _ _ peer users; do
    pid="$(grep -o 'pid=[0-9]*' <<< "${users}" | head -1 | cut -d= -f2)"
    name="$(grep -o '(("[^"]*"' <<< "${users}" | head -1 | cut -d'"' -f2)"
    [[ -n "${pid}" && "${own}" == *" ${pid} "* ]] && continue
    [[ "${name}" == "sshd" ]] && continue
    printf '%s\n' "${name:-another account}"
  done
  # batch scripts that are between requests still count
  ps -eo user=,args= | grep -E "(predict_snps|run_background_snps|audit_snp_background|benchmark)\.py" | grep -v grep |
    awk '{print "batch job (" $1 ")"}' || true
}

status_json() {
  local states=() s
  for s in "${services[@]}"; do states+=("$(systemctl --user is-active "${s}" 2>/dev/null || true)"); done
  local ready gpus users own
  ready="$(curl -s -m 3 "http://${PUBLIC_HOST}:${PUBLIC_REST_PORT}/readyz" 2>/dev/null || true)"
  gpus="$(nvidia-smi --query-gpu=index,name,memory.used,memory.total,utilization.gpu,uuid,memory.free --format=csv,noheader,nounits 2>/dev/null || true)"
  users="$(users_of_model | sort | uniq -c || true)"
  own="$(own_pids)"
  STATES="${states[*]}" READY="${ready}" GPUS="${gpus}" USERS="${users}" STARTING="$(starting && echo 1 || echo 0)" \
  PORT="${PUBLIC_REST_PORT}" HOSTNAME_S="${ALPHAGENOME_HOSTNAME}" START_LOG="${start_log}" OWN="${own}" \
  UNITS="${services[*]}" START_PID="${start_pid}" START_EXIT="${start_exit}" python3 - <<'EOF'
import json, os, re, subprocess, time
names = ["worker0", "worker1", "ui", "proxy", "chrombpnet"]
units = dict(zip(names, os.environ["UNITS"].split()))
states = dict(zip(names, os.environ["STATES"].split()))


def run(argv, timeout=15):
    """A command's output as text ("" when it is missing or fails); never raises."""
    try:
        p = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                           timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return ""
    return p.stdout.decode("utf-8", "replace")


def number(text):
    text = (text or "").strip()
    return int(text) if text.isdigit() else None


try:
    ready = json.loads(os.environ["READY"] or "null")
except ValueError:
    ready = None

# ---- AlphaGenome's own processes (PID -> service)
own = {}
for line in os.environ["OWN"].splitlines():
    pid, _, unit = line.strip().partition(" ")
    for name, u in units.items():
        if u == unit and pid.isdigit():
            own[int(pid)] = name

# ---- every process: (parent, account, command line)
procs = {}
for line in run(["ps", "-eo", "pid=,ppid=,user:32=,args="]).splitlines():
    parts = line.split(None, 3)
    if len(parts) >= 3 and parts[0].isdigit() and parts[1].isdigit():
        procs[int(parts[0])] = (int(parts[1]), parts[2], parts[3] if len(parts) > 3 else "")

PY_ARG = {"-W", "-X", "--check-hash-based-pycs"}


def short(pid, depth=0):
    """A short name for what a process runs: a Python module or script, else the program's name."""
    info = procs.get(pid)
    if not info:
        return ""
    parent, _, args = info
    words = args.split()
    if not words:
        return "?"
    exe = os.path.basename(words[0])
    rest = words[1:]
    if re.match(r"(python|pypy)[0-9.]*$", exe):
        i = 0
        while i < len(rest):
            w = rest[i]
            if w == "-m" and i + 1 < len(rest):
                return rest[i + 1][:80]
            if w.startswith("-m") and len(w) > 2:
                return w[2:][:80]
            if w == "-c":
                # workers of multiprocessing: their parent says what they are
                if "multiprocessing" in args and depth < 3 and parent in procs and parent != pid:
                    return short(parent, depth + 1)
                return exe + " -c"
            if w in PY_ARG:
                i += 2
                continue
            if w.startswith("-"):
                i += 1
                continue
            return os.path.basename(w)[:80]
        return exe
    if exe in ("Rscript", "node", "bash", "sh", "perl", "ruby", "julia", "java"):
        for w in rest:
            if not w.startswith("-"):
                return os.path.basename(w)[:80]
    return exe[:80]


# ---- the GPUs, and the programs holding their memory (compute processes)
gpus, by_uuid = [], {}
for line in os.environ["GPUS"].splitlines():
    parts = [p.strip() for p in line.split(",")]
    if len(parts) >= 5 and parts[0].isdigit():
        g = {"index": int(parts[0]), "name": parts[1], "used": number(parts[2]) or 0, "total": number(parts[3]) or 0,
             "util": number(parts[4]), "own": 0, "others": []}
        if len(parts) >= 7:
            g["free"] = number(parts[6])
            by_uuid[parts[5]] = g
        gpus.append(g)
service_gpus = {}  # service -> the GPU indices its processes use
held = {}  # (GPU index, account, command) -> [MiB, processes]
for line in run(["nvidia-smi", "--query-compute-apps=gpu_uuid,pid,used_memory",
                 "--format=csv,noheader,nounits"]).splitlines():
    parts = [p.strip() for p in line.split(",")]
    if len(parts) < 3 or parts[0] not in by_uuid or not parts[1].isdigit():
        continue
    g, pid, mem = by_uuid[parts[0]], int(parts[1]), number(parts[2]) or 0
    if pid in own:
        g["own"] += mem
        service_gpus.setdefault(own[pid], set()).add(g["index"])
        continue
    info = procs.get(pid)
    key = (g["index"], info[1] if info else "another account", short(pid) if info else "a hidden process")
    held.setdefault(key, [0, 0])
    held[key][0] += mem
    held[key][1] += 1
for (index, user, command), (mem, count) in sorted(held.items(), key=lambda x: -x[1][0]):
    for g in gpus:
        if g["index"] == index:
            g["others"].append({"user": user, "command": command, "memory": mem, "count": count})

# ---- the services: state, restarts, and what they logged since they started (CUDA out of memory, errors)
OOM = re.compile(r"CUDA out of memory|OutOfMemoryError|out of memory|with OOM on device|\bOOM when allocating|"
                 r"CUBLAS_STATUS_ALLOC_FAILED|CUDNN_STATUS_ALLOC_FAILED|ResourceExhaustedError", re.I)
EXCEPTION = re.compile(r"(?:^|\s)(?:[A-Za-z_][\w.]*\.)?[A-Za-z_]\w*(?:Error|Exception)(?::|$)")
ERROR = re.compile(r"Traceback \(most recent call last\)|\b(?:ERROR|CRITICAL|FATAL)\b|Killed|core dumped|"
                   r"Main process exited|Failed with result|[Ee]rror:")
LINE = re.compile(r"^(\d+(?:\.\d+)?) \S+ [^:]+: (.*)$")
now, mono_now = time.time(), time.monotonic()
services, oom = {}, []
props = "ActiveState,SubState,Result,NRestarts,ExecMainStatus,InactiveExitTimestampMonotonic"
blocks = run(["systemctl", "--user", "show", "-p", props] + [units[n] for n in names]).split("\n\n")
for name, block in zip(names, blocks):
    p = dict(line.partition("=")[::2] for line in block.splitlines() if "=" in line)
    info = {"state": p.get("ActiveState", ""), "sub": p.get("SubState", ""), "result": p.get("Result", ""),
            "restarts": number(p.get("NRestarts")) or 0, "exitStatus": number(p.get("ExecMainStatus"))}
    if name.startswith("worker"):
        found = sorted(service_gpus.get(name, ()))
        # its processes' GPU, else the unit's number (alphagenome-worker@N runs on physical GPU N)
        info["gpu"] = found[0] if len(found) == 1 else int(name[-1])
    elif len(service_gpus.get(name, ())) == 1:
        info["gpu"] = sorted(service_gpus[name])[0]
    began = number(p.get("InactiveExitTimestampMonotonic"))
    if began:
        info["since"] = round(now - (mono_now - began / 1e6), 1)
    # only a run that is still there (active, starting, restarting, failed): a cleanly stopped one is history
    if began and info["state"] not in ("inactive", ""):
        found_oom, error, exception = None, None, None
        out = run(["journalctl", "--user", "-u", units[name], "--since", "@{}".format(int(info["since"]) - 1),
                   "-o", "short-unix", "--no-pager", "-q", "-n", "5000"], timeout=20)
        for line in out.splitlines():
            m = LINE.match(line)
            if not m:
                continue
            t, text = float(m.group(1)), m.group(2).strip()
            if OOM.search(text):
                if found_oom is None:
                    found_oom = {"service": name, "gpu": info.get("gpu"), "count": 0, "first": t}
                found_oom.update(count=found_oom["count"] + 1, last=t, line=text[-400:])
            if EXCEPTION.search(text):
                exception = (t, text[-400:])
            elif ERROR.search(text):
                error = (t, text[-400:])
        if found_oom:
            oom.append(found_oom)
        last = exception or error
        if last:
            info["errorAt"], info["error"] = last
    services[name] = info

# ---- the page's last start: when, and how it ended
def mtime(path):
    try:
        return round(os.stat(path).st_mtime, 1)
    except OSError:
        return None


start = {"at": mtime(os.environ["START_PID"]), "exit": None, "ended": None}
try:
    with open(os.environ["START_EXIT"]) as f:
        start["exit"] = number(f.read())
    start["ended"] = mtime(os.environ["START_EXIT"])
except OSError:
    pass
tail, text = "", ""
try:
    with open(os.environ["START_LOG"], "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - 200000))
        text = f.read().decode("utf-8", "replace")
    tail = text[-1500:]
except OSError:
    pass
if start["exit"]:
    # the key lines of a failed start (deploy/start.sh): its host checks, its timeout, or its last words
    lines = text.splitlines()
    cut = next((i for i, l in enumerate(lines) if l.startswith("Startup diagnostics for")), len(lines))
    m = re.search(r"timed out after (\d+) seconds", text)
    checks = next((i for i, l in enumerate(lines) if "Host checks failed" in l), None)
    start["timedOut"] = int(m.group(1)) if m else None
    start["hostChecks"] = ([l.strip() for l in lines[max(0, checks - 8):checks] if l.strip()][-6:]
                           if checks is not None else None)
    start["lastLines"] = [l.strip()[:300] for l in lines[:cut] if l.strip()][-6:]

users = []
for line in os.environ["USERS"].splitlines():
    n, _, what = line.strip().partition(" ")
    if what:
        users.append({"what": what, "count": int(n)})
ok = isinstance(ready, dict) and ready.get("ready") is True and ready.get("healthy") == 2
print(json.dumps({"host": os.environ["HOSTNAME_S"], "port": int(os.environ["PORT"]), "services": states,
                  "running": any(states.get(k) in ("active", "activating", "reloading") for k in names[:4]),
                  "ready": bool(ok and states.get("ui") == "active"), "starting": os.environ["STARTING"] == "1",
                  "gpus": gpus, "users": users, "startLog": tail, "serviceInfo": services, "oom": oom,
                  "start": start}))
EOF
}

case "${request}" in
  status)
    status_json
    ;;
  start)
    if starting; then echo '{"started": false, "reason": "already starting"}'; exit 0; fi
    mkdir -p "${log_dir}"
    rm -f "${start_exit}"
    # detached: the SSH command returns at once and the start goes on (start.sh waits up to its timeout for the GPUs);
    # its exit code is kept for the status (why a start failed)
    setsid nohup bash -c 'bash "$1" > "$2" 2>&1 < /dev/null; echo "$?" > "$3"' omics-studio-start \
      "${ROOT}/deploy/start.sh" "${start_log}" "${start_exit}" > /dev/null 2>&1 < /dev/null &
    echo $! > "${start_pid}"
    echo '{"started": true}'
    ;;
  stop|stop-force)
    if [[ "${request}" == "stop" ]]; then
      busy="$(users_of_model | sort -u | paste -sd ', ' - || true)"
      if [[ -n "${busy}" ]]; then
        printf '{"stopped": false, "reason": "in use by %s"}\n' "${busy//\"/}"
        exit 3
      fi
    fi
    if starting; then kill -- "-$(<"${start_pid}")" 2>/dev/null || kill "$(<"${start_pid}")" 2>/dev/null || true; fi
    rm -f "${start_pid}" "${start_exit}"
    bash "${ROOT}/deploy/stop.sh" > "${log_dir}/omics-studio-stop.log" 2>&1 || { tail -5 "${log_dir}/omics-studio-stop.log" >&2; exit 1; }
    echo '{"stopped": true}'
    ;;
  restart-web)
    busy="$(users_of_model | sort -u | paste -sd ', ' - || true)"
    if [[ -n "${busy}" ]]; then
      printf '{"restarted": false, "reason": "in use by %s"}\n' "${busy//\"/}"
      exit 3
    fi
    if systemctl --user is-active --quiet alphagenome-proxy.service; then
      systemctl --user restart alphagenome-ui.service alphagenome-proxy.service
      echo '{"restarted": true}'
    else
      echo '{"restarted": false, "reason": "not running"}'
    fi
    ;;
esac
