# Sign-in

Omics Canvas asks everyone to sign in before any page, API or data file answers: with a **THOR account** (the
account's own password, checked by the system as a login would) or an **access password** from the admin page, for
people without an account. "Keep me signed in" lasts a year from the last use, in the same browser. JupyterLab, where
the gateway serves it (`/lab`), keeps its own sign-in; GREAT's programming interfaces (rGREAT, `greatStart.php`) stay open, and never read
the server's files. On another server the pages say its name instead of THOR (`VIZHUB_SERVER_LABEL` in `deploy/site.env`;
empty: made from the host name, `sessions.server_label`).

| Path | Role |
| --- | --- |
| `server.py` | the sign-in page and API (`/auth/`), the admin page (`/admin/`); 127.0.0.1:8895, `vizhub-auth.service` |
| `sessions.py` | the session store and `Gate`, imported by every backend (hub, Genome Canvas, GREAT) to check the cookie |
| `verify.py` | THOR account passwords: PAM through `pam_check`, or an SSH login to this machine until that is installed |
| `pam_check.py`, `install-pam-helper.sh` | the root-owned PAM helper and its one-time installation |
| `logs.py` | Admin → Logs: the logs of this checkout, their sizes, and clearing them |
| `rsa.py`, `web/login.mjs` | the password is RSA-encrypted in the browser before it is sent (plain-HTTP sites) |
| `web/` | `login.html`, `admin.html`, their scripts and styles (`base.css`, `fonts/`: Genome Canvas's look) |
| `tests/` | `python3 -m unittest discover -s tests` (in CI) |

## How it works

- One cookie for the whole site, `omics_canvas_session` (`HttpOnly`, `SameSite=Lax`, `Path=/`), holds a random token;
  the server keeps its SHA-256 in `state/auth/auth.sqlite3` with who signed in, how, from where and when.
- The hub, Genome Canvas and GREAT each check it (`sessions.Gate`, cached 15 s) when `OMICS_CANVAS_AUTH` names the
  state folder (the units set it while `VIZHUB_SIGN_IN=on` in `deploy/site.env`). Without a session a page redirects
  to `/auth/login?next=<the page>` and returns there after signing in; the API and data answer 401.
- Being on the server is no sign-in. The hub and GREAT sign their calls to Genome Canvas with `X-Omics-Internal`: the time,
  and the HMAC-SHA256 of the called service's name and the time under `state/auth/internal.key` (random, 600, made by the
  first backend that starts). Within 60 s, from 127.0.0.1 and without `X-Forwarded-For` (not through the gateway, which
  drops the header) that service trusts the call, and no other does. A key that is too short, another account's or open to
  others is refused, and the log says so: delete it, a new one is made.
- To ask a backend from the command line, as the account running the site:
  `python3 auth/sessions.py internal-header hub | curl -s -H @- http://127.0.0.1:8893/hub/api/…` (it prints one such header,
  never the key; not as an argument of `curl`, which other users can read). The services: `hub`, `genome-canvas`, `great`,
  `alphagenome`; Omics Workbench takes no internal calls.
- Open without a session: `/auth/*`, the health checks, and GREAT's `/great/public*/cgi-bin/*.php` and `/great/rgreat.R`.
- Sessions with "keep me signed in" end `rememberDays` (365) after their last use, others when the browser closes or
  after `idleHours` (12) without use. A session of an access password ends when the password expires, is disabled or
  deleted.
- Workspaces (Genome Canvas's `genome_canvas_workspace` cookie, `Path=/genome-canvas/`, also used by the hub and
  GREAT): signing in with a THOR account selects that account's Home workspace (`/home/<account>`, `--home-root`);
  an access password, and signing out, clear it, and Genome Canvas keeps an access-password visitor's choice only for
  the browser session, so they choose a workspace on each visit (the home page opens the chooser).
- `/auth/logout?next=<page>` signs out and returns to that page after signing in again (the Mac apps' **Sign Out**).
- Failed sign-ins: 5 within 15 minutes lock that address, and that account, for 15 minutes (settings).

## THOR account passwords

The site runs as an ordinary account, which cannot read other accounts' passwords. Install the PAM helper once:

```bash
sudo auth/install-pam-helper.sh
```

It copies `pam_check.py` to `/usr/local/lib/omics-canvas/pam_check` (root-owned, local disk: files on NFS can be
changed by other users), adds the PAM service `/etc/pam.d/omics-canvas` (`common-auth` + `common-account`, as a login)
and `/etc/sudoers.d/omics-canvas`, which lets the account running the site run only that command as root. Undo with
`sudo rm -r /usr/local/lib/omics-canvas /etc/pam.d/omics-canvas /etc/sudoers.d/omics-canvas`.

Until then (and if sudo is refused) passwords are checked by an SSH login to 127.0.0.1 with the account and password
(SSH checks them with PAM as root; the account then runs `true`). That needs SSH password logins, which THOR allows;
failed attempts appear in `/var/log/auth.log`. The admin page shows which check is in use.

## The admin page

`/admin/` (administrators: `admins` in the settings, by default the account that runs the site):

- **Access passwords**: name, password (typed or generated; shown once, stored as a PBKDF2 hash), valid until,
  note; disable, re-enable, change the expiry, delete. The table shows the last use, uses and people signed in.
- **THOR accounts**: every account of the machine that is not a system account (`getpwall`, uid from `minUid`), its last
  sign-in and open sessions, and a switch **May sign in**. It is a block list (`disabledAccounts`): new accounts may sign
  in. Switching one off ends its sessions at once (the backends notice within 15 s) and answers later attempts exactly
  as a wrong password; the log says why. Administrators' accounts cannot be switched off, nor a switched-off account
  made an administrator. An account whose login is disabled on THOR (shell `nologin` or `false`), an administrator's
  too, cannot sign in either, its open sessions end within about a minute, and its switch is locked.
  API: `GET /admin/api/accounts?q=`, `POST /admin/api/accounts/<account>` `{"disabled": true}`.
- **Signed-in sessions**: who, how, from where, browser, since, last use, until; sign any other session out.
- **Settings**: administrators, keep-me-signed-in days, idle hours, lockout attempts and minutes, the lowest uid that
  may sign in (1000: no system accounts), an optional allowed list (`allowedAccounts`: when filled in, only these
  accounts, less the switched-off ones; it does not end sessions that are open).
- **Sign-in log**: the last 300 attempts (kept 180 days).
- **GREAT**: GREAT's request limits and its stored results (`great/README.md`).
- **Servers**, **Workbench**: the lab servers' load and list, Omics Workbench's settings (`workbench/README.md`).
- **Logs** (`logs.py`, `/admin/api/logs`): each log with its size, entries and age, and what clearing does — the
  gateway access log (clear, or keep the last 7 days; cut in place while the gateway goes on appending), the old
  Apache logs, the sign-in log (clear, or keep 30 days; clearing also ends lockouts), the logs of finished conversions,
  the job folders of finished shared downloads, the servers' load history (Workbench's memory,
  `/workbench/api/servers/history`). Logs of running jobs are never touched. The system journal belongs to root: the
  page shows its size and `sudo journalctl --vacuum-time=14d`.

## Turning it off

`VIZHUB_SIGN_IN=off` in `deploy/site.env`, then `./vizhubctl configure --yes && ./vizhubctl restart`: the backends no
longer check sessions. A stand-alone Genome Canvas or GREAT, the Mac app's This Mac mode and the tests never ask for it.

## Security notes

- Over plain HTTP the password itself is encrypted in the browser (RSA-2048, a key made when the server starts and a
  single-use nonce per form), but the session cookie is not: someone who can read the network traffic could reuse it.
  Serving the site over HTTPS closes that gap.
- Anyone who can run commands on THOR can reach the backends' ports on 127.0.0.1 directly, and is asked to sign in there
  as everywhere (until 2026-12-28 such requests were trusted). Whoever sees a signature can use it for 60 s, but
  only on the service it was made for: one caught on a stopped Genome Canvas's port opens neither the hub nor GREAT.
