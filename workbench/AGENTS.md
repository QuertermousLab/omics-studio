# Omics Workbench — guide for agents and new sessions

User documentation: [README.md](README.md). The repository rules in [../AGENTS.md](../AGENTS.md) apply.

- `server.py` (HTTP, routes, permissions), `servers.py` (server list and load monitor: `COLLECTOR` runs with python3 on
  each server every 20 s), `remote.py` (local or SSH execution; sshpass with the password in the environment, public-key
  login off when a password is given; ControlMaster sockets in the runtime folder, named by a keyed hash that includes the
  password), `jobs.py` (job records, `WRAPPER`, polling, logs, e-mail), `fastq.py` (scanning and sample grouping),
  `folders.py` (the folder picker's listing, the storages of a server, and the rules of downloads without an account;
  also sent to python3 on the other servers: standard library, Python 3.6),
  `pipelines.py` (bulk and Cell Ranger / Seurat job scripts, path checks), `download.py` (sources and download scripts),
  `scripts/sc_analysis.R` (the Seurat / Signac analysis), `bcl.py` (BCL to FASTQ: run folders, sample sheets, the
  bcl-convert job) with `scripts/bcl_summary.py` (its summary, copied into the job folder). The pages are the hub's (`hub/web/src/workbench-page.ts`,
  `hub/web/src/workbench/`, `hub/web/pages/workbench.html`, `./vizhubctl build`); `server.py` serves
  `hub/static/workbench.html` for every page address. The admin page's Servers and Workbench tabs:
  `auth/web/admin-servers.mjs`.
- **Running jobs belong to people**: never stop, remove or rerun someone's job, and never delete a job folder (the app
  itself does so only for downloads without an account, below). Jobs are
  detached (setsid) and the unit has `KillMode=process`, so `./vizhubctl restart workbench` is safe; jobs run with a
  password are then followed through NFS, or ask for the password again.
- **Passwords**: account passwords reach the server encrypted (`rsa:` fields, decrypted in `decrypt_passwords`), stay in
  memory, and never go into a file, a log, a job record or a command line. Download secrets (delivery passwords) go to
  the job in `secrets.env` (mode 600, deleted by `run.sh` as it starts). Keep it that way.
- **Who may do what on a server** (run, check, scan, browse, read a label reference: one rule, `App.target`): with an
  account and its password, as that account; without a password only administrators (the service's key, the account set in
  Admin → Servers). An `.rds` can carry code, so `reference()` reads it in the person's account too, never the service's.
  The one exception, for anyone signed in: **downloads without an account** and the picker for them
  (`App.shared_download`; the user's decisions, 2026-11-13 and 2026-12-22; the same rules on THOR and elsewhere):
  - Both fields empty, any server; `shared: true`, `umask 0000`; the service's account on THOR, the server's account
    elsewhere (only those have the AWS profiles; a name without its password is refused elsewhere).
  - Where (`folders.open_folder`, asked on that server before the start and again by the script): the nearest existing
    folder is on a network mount, writable by everyone, every folder above it open to others, reached through no link, in
    nobody's home; on THOR also below `/nfs` (`shared_folder`). At least 5 % of the volume stays free (refused before
    the start; `SPACE_WATCH` stops the job, exit 75, and removes what had arrived).
  - Nothing is overwritten: the root must be new, or made by an earlier download of the same source (known from the job
    records, never from a file). The script makes the root with a plain `mkdir`, works in `<root>/.wb-incoming` (mode
    700, entered with `cd`, so every tool writes below its own current folder) and `folders.publish` gives the files
    their names with `link(2)`, which fails when a name is taken. Any new tool must write below `WB_ROOT`, never by
    the root's path. Not covered: the finished files are writable by everyone, so other people can change them.
  - The job folder is private (`jobs.PRIVATE_RUNS` on THOR; `~/.omics-workbench/runs/<id>` of the account elsewhere,
    mode 700); removing the job record removes it and an unfinished `.wb-incoming` (`jobs.tidy`); `read_file` refuses;
    the person's environment lines are ignored (they are commands, and would run in the account that holds the keys).
  - Keys stay hidden: every JSON answer and e-mail goes through `remote.hide_keys`; AWS profiles are only tested by
    section name, on the server; credentials are never copied to a server or put into a job.
  - Without an account the picker shows only folders open to everyone below the network mounts (THOR: below `/nfs`),
    resolved on that server, never file names (`folders.list_open`).
- A path chosen on one server says nothing about another (mounts and programs differ): never read a job's output through
  THOR's file system unless the job ran there or its job folder is visible (`jobs.readable_here`). No download writes
  outside its destination (`..` refused in `download.py`, `inside_destination` in `server.py`).
- Listings (`list_remote`, up to `MAX_ENTRIES`) stay on the server in `source["listing"]` (all sources together at most
  `LISTED_MAX` entries); the page gets totals and one folder at a time (`download/folder`, `listing_folder`), never the
  list. A cut list (`truncated`) says nothing about what a folder holds: its size is unknown (`plan()["sized"]`), and no
  tool may copy folders file by file from it (`_complete`).
- `plan()["needs"]` is what a download needs (one of several programs, an AWS profile): the check and the script test the
  same list, and tools missing on the server are skipped. rclone before 1.55 (BORDEAUX has 1.50) counts as missing.
- **Requests without an account never get what this account can reach** (2026-12-22): its SSH key opens accounts on the
  other servers and the backends' ports answer on loopback. Shared downloads (`options["guarded"]`) and every listing for a
  non-administrator (`list_remote(guarded=True)`), set by `server.py` and never by the page, go through `download.guard()`:
  sftp only with a password in the source; http(s) / ftp(s) only to public addresses, sftp not to this machine. The
  commands hold by themselves too: `GUARD_SSH_OPTS` (no key, agent, ssh config; also lftp's `connect-program`), an empty
  `HOME`, http(s) through `_guard_proxy` (checks the address it connects to, so redirects and changed DNS answers stay
  outside), no lftp redirects (`file://`). A new transport or tool needs the same. The environment lines (`setup`) are
  commands: `start_job` drops them from shared jobs. `_validate_source` (every request, listings too) refuses line
  breaks and a leading `-`, which lftp and curl would run as commands or options.
- Every value from a page reaches a script through `shlex.quote`; sample and group names are checked (`name_ok`).
- The pipelines are the lab's [Pipelines-Wrappers](https://github.com/QuertermousLab/Pipelines-Wrappers) (settings
  `wrappers`, default `/nfs/baldar/quanyiz/app/Pipelines-Wrappers`, its own repository). `RNAseq.sh -c` (comparisons)
  and `ATACseq.sh -M` (MACS2 options) were added there for these pages; the sample scanning of ChIP-seq / ATAC-seq is
  done here (`fastq.py`), and ChIP peak calling (MACS2 with controls) is in `pipelines.bulk_script`.
- BCL to FASTQ (`bcl.py`; 2026-12-22): bcl-convert 4.4.6 only (`/usr/bin/bcl-convert` on THOR, FREYA, LOKI, CHAMPAGNE;
  bcl2fastq and `cellranger mkfastq` are not used). The i5 rule and the experiment behind it are in the module's
  docstring: repeat it (`--first-tile-only`, seconds) before changing the rule or after a bcl-convert update. 10x's
  index tables are read at run time from the installed Cell Ranger (`tenkit/sample_index.py`, its syntax tree, never
  executed; setting `cellranger`): never copy them into this public repository, tests use made-up names. Everything
  about a run is read with `Target.run` on the chosen server in the person's account (not every server sees the same
  mounts); the run folder is never written to. The page has no rules of its own: `POST bcl/table` checks the table
  and writes the sheet, and the check and the job let bcl-convert validate it before anything is written.
- Mail: THOR's postfix runs (enabled 2026-11-13; it delivers directly, no relay host); Admin → Workbench can switch to
  SMTP or sendmail on another server.
- To test without signing in: run a second instance with sign-in off on another port and its own state
  (`env -u OMICS_CANVAS_AUTH python3 workbench/server.py --port 18896 --state <scratch>`); never create sign-in sessions.
