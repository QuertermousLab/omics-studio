#!/usr/bin/env python3
"""Server settings of an Omics Studio deployment (run as ./vizhubctl configure).

Reads deploy/site.env (or the THOR defaults in deploy/site.env.example), asks for each setting (Enter keeps it) or
takes them as options, writes deploy/site.env and generates from the templates:
  gateway/apache.conf                      from gateway/apache.conf.in
  deploy/generated/systemd/*.service       from deploy/systemd/*.service.in (linked by ./vizhubctl install)
  hub/config.json                          host, port, publicUrl, workspaceApi, Genome Canvas, GREAT and Workbench health (other keys kept)

  ./vizhubctl configure                                   ask, with the current values as defaults
  ./vizhubctl configure --yes                             regenerate from deploy/site.env without asking
  ./vizhubctl configure --listen 127.0.0.1 --port 9892 --public-url http://localhost:9892 --no-jupyter --yes
"""
import argparse
import getpass
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'auth'))
import sessions  # noqa: E402  (host_label)

SITE = ROOT / 'deploy' / 'site.env'
EXAMPLE = ROOT / 'deploy' / 'site.env.example'
UNITS = ['vizhub-hub.service', 'genome-canvas.service', 'vizhub-great.service', 'vizhub-auth.service', 'vizhub-workbench.service',
         'vizhub-alphagenome.service', 'vizhub-gateway.service']
GENERATED = ROOT / 'deploy' / 'generated' / 'systemd'

# (key, option, question) in the order they are asked; {server}: this server's name
SETTINGS = [
    ('VIZHUB_LISTEN', 'listen', 'IP the gateway listens on (0.0.0.0 = all interfaces, 127.0.0.1 = only through port forwarding)'),
    ('VIZHUB_PORT', 'port', 'Gateway port'),
    ('VIZHUB_PUBLIC_URL', 'public-url', 'Address people open in the browser (behind port forwarding e.g. http://localhost:<port>)'),
    ('VIZHUB_SERVER_NAME', 'server-name', 'Server name (host name or IP)'),
    ('VIZHUB_SERVER_LABEL', 'server-label', 'What the pages call this server, e.g. LAB1 (empty: made from the host name)'),
    ('VIZHUB_HUB_PORT', 'hub-port', 'Hub backend port (127.0.0.1)'),
    ('VIZHUB_CANVAS_PORT', 'canvas-port', 'Genome Canvas port (127.0.0.1)'),
    ('VIZHUB_GREAT_PORT', 'great-port', 'GREAT port (127.0.0.1)'),
    ('VIZHUB_AUTH_PORT', 'auth-port', 'Sign-in server port (127.0.0.1)'),
    ('VIZHUB_WORKBENCH_PORT', 'workbench-port', 'Omics Workbench port (127.0.0.1)'),
    ('VIZHUB_ALPHAGENOME_PORT', 'alphagenome-port', 'AlphaGenome control port (127.0.0.1)'),
    ('VIZHUB_ALPHAGENOME_TUNNEL_PORT', 'alphagenome-tunnel-port', "This machine's end of the SSH tunnel to AlphaGenome (127.0.0.1)"),
    ('VIZHUB_ALPHAGENOME_SSH', 'alphagenome-ssh', 'AlphaGenome GPU server, user@host (restricted key, see alphagenome/README.md; empty: none)'),
    ('VIZHUB_ALPHAGENOME_NAME', 'alphagenome-name', "The GPU server's name on the page"),
    ('VIZHUB_ALPHAGENOME_REMOTE_PORT', 'alphagenome-remote-port', "AlphaGenome's proxy port on the GPU server"),
    ('VIZHUB_ALPHAGENOME_IDLE_MINUTES', 'alphagenome-idle-minutes', 'Stop AlphaGenome after this many minutes without use (0: never)'),
    ('VIZHUB_ALPHAGENOME_GPU_MEMORY_GB', 'alphagenome-gpu-memory-gb', 'Free GPU memory (GB) AlphaGenome needs on each GPU: the page warns below it (0: never)'),
    ('VIZHUB_SIGN_IN', 'sign-in', 'Ask everyone to sign in ({server} account or access password): on / off'),
    ('VIZHUB_JUPYTER_PORT', 'jupyter-port', 'JupyterLab port behind the gateway (empty: none)'),
    ('VIZHUB_JUPYTER_BIN', 'jupyter-bin', 'JupyterLab executable'),
    ('VIZHUB_SSH_HOST', 'ssh-host', 'SSH host for port forwarding from outside (empty: none)'),
    ('VIZHUB_SSH_PORT', 'ssh-port', 'SSH port'),
    ('VIZHUB_DATA_ROOTS', 'data-roots', 'Data folders the data pages browse (colon-separated)'),
    ('VIZHUB_GATEWAY', 'gateway', 'Gateway: apache, python (gateway/gateway.py) or auto (Apache when installed)'),
    ('VIZHUB_APACHE_BIN', 'apache-bin', 'Apache executable'),
    ('VIZHUB_APACHE_MODULES', 'apache-modules', 'Apache modules folder'),
]
PORTS = {'VIZHUB_PORT', 'VIZHUB_HUB_PORT', 'VIZHUB_CANVAS_PORT', 'VIZHUB_GREAT_PORT', 'VIZHUB_AUTH_PORT', 'VIZHUB_WORKBENCH_PORT', 'VIZHUB_SSH_PORT',
         'VIZHUB_ALPHAGENOME_PORT', 'VIZHUB_ALPHAGENOME_TUNNEL_PORT', 'VIZHUB_ALPHAGENOME_REMOTE_PORT'}


def read_env(path):
    values = {}
    for line in path.read_text().splitlines():
        m = re.match(r'^\s*([A-Z_]+)=(.*)$', line)
        if m:
            values[m.group(1)] = m.group(2).strip().strip('"\'')
    return values


def write_env(values):
    """deploy/site.env: the example's comments and order, with these values."""
    out = []
    for line in EXAMPLE.read_text().splitlines():
        m = re.match(r'^\s*([A-Z_]+)=', line)
        out.append(f'{m.group(1)}={values.get(m.group(1), "")}' if m else line)
    SITE.write_text('\n'.join(out) + '\n')


def valid(key, value):
    if key in PORTS:
        return value.isdigit() and 0 < int(value) < 65536
    if key == 'VIZHUB_JUPYTER_PORT':
        return value == '' or (value.isdigit() and 0 < int(value) < 65536)
    if key == 'VIZHUB_GATEWAY':
        return value in ('auto', 'apache', 'python')
    if key == 'VIZHUB_ALPHAGENOME_IDLE_MINUTES':
        return value.isdigit()
    if key == 'VIZHUB_ALPHAGENOME_GPU_MEMORY_GB':
        return bool(re.fullmatch(r'[0-9]+(\.[0-9]+)?', value))
    if key == 'VIZHUB_ALPHAGENOME_SSH':
        return value == '' or bool(re.fullmatch(r'[A-Za-z0-9._-]+@[A-Za-z0-9.:_-]+', value))
    if key == 'VIZHUB_SIGN_IN':
        return value in ('on', 'off')
    if key == 'VIZHUB_SERVER_LABEL':  # it goes into site.env (which vizhubctl sources), the units and the pages
        return value == '' or bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,31}', value))
    if key == 'VIZHUB_LISTEN':
        return bool(re.fullmatch(r'[0-9.]+|\[?[0-9a-fA-F:]+\]?|\*', value))
    if key == 'VIZHUB_PUBLIC_URL':
        return bool(re.match(r'^https?://[^/\s]+$', value.rstrip('/')))
    return True


def server_label(values):
    """The setting, else made from the host name (never another server's)."""
    return values.get('VIZHUB_SERVER_LABEL') or sessions.host_label()


def render(template, values, out):
    jupyter = bool(values['VIZHUB_JUPYTER_PORT'])
    text = template.read_text()
    text = text.replace('@jupyter-unit@', 'jupyter-lab.service ' if jupyter else '')
    text = text.replace('@jupyter-label@', ' and JupyterLab' if jupyter else '')
    lines = []
    for line in text.splitlines():
        if line.startswith('@jupyter@'):
            if not jupyter:
                continue
            line = line[len('@jupyter@'):]
        lines.append(line)
    text = '\n'.join(lines) + '\n'
    for key, value in values.items():
        text = text.replace(f'@{key}@', value)
    left = re.findall(r'@[A-Z_]+@', text)
    if left:
        raise SystemExit(f'{template}: no value for {", ".join(sorted(set(left)))}')
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)


def update_hub_config(values):
    path = ROOT / 'hub' / 'config.json'
    created = not path.exists()
    config = json.loads((path if path.exists() else ROOT / 'hub' / 'config.example.json').read_text())
    canvas = values['VIZHUB_CANVAS_PORT']
    config.update(host='127.0.0.1', port=int(values['VIZHUB_HUB_PORT']), publicUrl=values['VIZHUB_PUBLIC_URL'].rstrip('/'),
                  workspaceApi=f'http://127.0.0.1:{canvas}/api/workspaces')
    great = values['VIZHUB_GREAT_PORT']
    workbench = values['VIZHUB_WORKBENCH_PORT']
    services = [s for s in config.get('services') or [] if s.get('id') not in ('genome-canvas', 'great', 'workbench')]
    config['services'] = [dict(id='genome-canvas', name='Genome Canvas', url='/genome-canvas/', health=f'http://127.0.0.1:{canvas}/api/health'),
                          dict(id='great', name='GREAT', url='/great/', health=f'http://127.0.0.1:{great}/great/api/health'),
                          dict(id='workbench', name='Omics Workbench', url='/workbench/',
                               health=f'http://127.0.0.1:{workbench}/workbench/api/health')] + services
    if created:
        roots = [r for r in values['VIZHUB_DATA_ROOTS'].split(':') if r]
        config['roots'] = [dict(label=r if r != '/nfs' else 'Shared NFS', path=r) for r in roots]
    path.write_text(json.dumps(config, indent=2) + '\n')
    return created


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for key, option, question in SETTINGS:
        ap.add_argument(f'--{option}', dest=key, help=question.format(server=sessions.host_label()))
    ap.add_argument('--no-jupyter', action='store_true', help='no JupyterLab behind the gateway')
    ap.add_argument('--yes', '-y', action='store_true', help='do not ask; keep the current values for what is not given')
    a = ap.parse_args()

    values = read_env(EXAMPLE)
    if SITE.exists():
        values.update(read_env(SITE))
    values.update({k: v for k, v in vars(a).items() if k.startswith('VIZHUB_') and v is not None})
    if a.no_jupyter:
        values['VIZHUB_JUPYTER_PORT'] = ''
    ask = not a.yes and sys.stdin.isatty()
    if ask:
        print('Omics Studio server settings — Enter keeps the value in [brackets], - leaves it empty.\n')
    for key, option, question in SETTINGS:
        if ask and getattr(a, key) is None and not (a.no_jupyter and key == 'VIZHUB_JUPYTER_PORT'):
            while True:
                answer = input(f'{question.format(server=server_label(values))}\n  [{values.get(key, "")}] ').strip()
                value = values.get(key, '') if answer == '' else ('' if answer == '-' else answer)
                if valid(key, value):
                    values[key] = value
                    break
                print('  not valid, try again')
        elif not valid(key, values.get(key, '')):
            raise SystemExit(f'{key}={values.get(key, "")!r} is not valid (--{option})')
    values['VIZHUB_PUBLIC_URL'] = values['VIZHUB_PUBLIC_URL'].rstrip('/')
    used = [values[k] for k in ('VIZHUB_PORT', 'VIZHUB_HUB_PORT', 'VIZHUB_CANVAS_PORT', 'VIZHUB_GREAT_PORT', 'VIZHUB_AUTH_PORT',
                                'VIZHUB_WORKBENCH_PORT', 'VIZHUB_ALPHAGENOME_PORT', 'VIZHUB_ALPHAGENOME_TUNNEL_PORT',
                                'VIZHUB_JUPYTER_PORT') if values[k]]
    if len(set(used)) != len(used):
        raise SystemExit(f'the gateway, hub, Genome Canvas, GREAT, sign-in, Workbench, AlphaGenome and JupyterLab need different ports: {", ".join(used)}')

    label = server_label(values)
    if not label or not valid('VIZHUB_SERVER_LABEL', label):
        raise SystemExit(f'The host name gives no usable name for this server ({label!r}): set one with --server-label')

    write_env(values)
    context = dict(values, VIZHUB_SERVER_LABEL=label, VIZHUB_DIR=str(ROOT), VIZHUB_USER=getpass.getuser(),
                   VIZHUB_AUTH_STATE=str(ROOT / 'state' / 'auth') if values['VIZHUB_SIGN_IN'] == 'on' else '')
    # Apache when it is installed, else the Python gateway with the same routes (gateway/gateway.py)
    if values['VIZHUB_GATEWAY'] == 'python' or (values['VIZHUB_GATEWAY'] == 'auto' and not Path(values['VIZHUB_APACHE_BIN']).exists()):
        jupyter = f" --jupyter {values['VIZHUB_JUPYTER_PORT']}" if values['VIZHUB_JUPYTER_PORT'] else ''
        context['VIZHUB_GATEWAY'] = 'Python'
        context['VIZHUB_GATEWAY_EXEC'] = (
            f"ExecStart=/usr/bin/env python3 {ROOT}/gateway/gateway.py --listen {values['VIZHUB_LISTEN']} --port {values['VIZHUB_PORT']}"
            f" --server-name {values['VIZHUB_SERVER_NAME']} --hub {values['VIZHUB_HUB_PORT']} --canvas {values['VIZHUB_CANVAS_PORT']}"
            f" --great {values['VIZHUB_GREAT_PORT']} --auth {values['VIZHUB_AUTH_PORT']} --workbench {values['VIZHUB_WORKBENCH_PORT']}"
            f" --alphagenome {values['VIZHUB_ALPHAGENOME_PORT']}{jupyter}"
            f" --log {ROOT}/gateway/logs/access.log\nEnvironment=PYTHONUNBUFFERED=1")
    else:
        context['VIZHUB_GATEWAY'] = 'Apache'
        context['VIZHUB_GATEWAY_EXEC'] = (f"ExecStart={values['VIZHUB_APACHE_BIN']} -f {ROOT}/gateway/apache.conf -DFOREGROUND\n"
                                          f"ExecReload={values['VIZHUB_APACHE_BIN']} -f {ROOT}/gateway/apache.conf -k graceful")
    render(ROOT / 'gateway' / 'apache.conf.in', context, ROOT / 'gateway' / 'apache.conf')
    for unit in UNITS:
        render(ROOT / 'deploy' / 'systemd' / f'{unit}.in', context, GENERATED / unit)
    dropin = GENERATED / 'jupyter-lab.service.d' / 'vizhub-gateway.conf'
    if values['VIZHUB_JUPYTER_PORT']:
        render(ROOT / 'deploy' / 'systemd' / 'jupyter-lab.service.d' / 'vizhub-gateway.conf.in', context, dropin)
    elif dropin.exists():
        dropin.unlink()
    created = update_hub_config(values)

    print(f'Wrote deploy/site.env, gateway/apache.conf, deploy/generated/systemd/ and hub/config.json{" (new)" if created else ""}.')
    print('Next: ./vizhubctl install (first time, or after changing ports) and ./vizhubctl restart — check the running')
    print('conversions first (see AGENTS.md). ./vizhubctl status shows the addresses and the port forwarding command.')


if __name__ == '__main__':
    main()
