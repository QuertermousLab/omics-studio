# Omics Studio — guide for agents and new sessions

The project is **Omics Studio** (named Omics Canvas until 2026-11-13): 1. Genome Canvas (+ GREAT, AlphaGenome), 2. Omics Canvas (the
hub's viewers, unchanged), 3. Omics Workbench (`workbench/`, analysis; its own guide [workbench/AGENTS.md](workbench/AGENTS.md)).
Internal names stay as they were (`vizhub-*` units, `vizhubctl`, the `omics_canvas_session` cookie, the PAM service `omics-canvas`); the GitHub repository is `omics-studio` (renamed 2026-11-13; GitHub redirects the old address).

Read this before changing anything. User documentation: [README.md](README.md). Genome Canvas has its
own detailed guide, [genome-canvas/AGENTS.md](genome-canvas/AGENTS.md) (GREAT: [great/AGENTS.md](great/AGENTS.md)) — follow it for anything in
`genome-canvas/` (cache-busting rules, decisions such as "track colors never change", macOS client).

## Layout and where it runs

- Repository https://github.com/QuertermousLab/omics-studio (public; formerly `omics-canvas`, before that `genome-canvas`), branch `main`.
- THOR (`quanyiz@171.65.68.140`): the checkout `/home/quanyiz/vizhub` (THOR's own disk; moved from
  `/nfs/baldar/quanyiz/vizhub` on 2026-12-23, where a link to it remains) **is the live deployment** of
  everything on port 8892 (gateway `gateway/apache.conf`, systemd user units, managed with `./vizhubctl`). Server
  settings live in `deploy/site.env` (local; defaults `deploy/site.env.example` = THOR): edit the templates
  `gateway/apache.conf.in` and `deploy/systemd/*.in`, never the generated `gateway/apache.conf` or
  `deploy/generated/`; `./vizhubctl configure --yes` regenerates, `./vizhubctl install` relinks the units. `state/`, `hub/venv/`, `hub/static/`, `hub/config.json` and Genome Canvas's
  `genomecanvas.config.json` / `.genomecanvas/` are local and never committed.
- BORDEAUX (`CVMED-bordeaux`) is a second deployment with its own `deploy/site.env`. Never write a server's name into a
  visible text: `auth/sessions.py` `server_label()` gives it (`VIZHUB_SERVER_LABEL`, empty: made from the host name by
  `host_label()`; `./vizhubctl configure` puts it into the units), pages have `__SERVER__` where the hub and the auth server
  serve them, scripts read `<html data-server>` and escape it. `auth/tests/test_server_label.py` finds names written out.
- `hub/server.py` (FastAPI, 127.0.0.1:8893): the home page (served at the gateway's `/`; `/hub/` redirects there, the API
  and assets stay under `/hub/api/`, `/hub/static/`), viewer pages, API, conversion queue. Every module has a top-level
  address beside the others (`/genome-canvas/`, `/great/`, `/spatial/`, `/single-cell/`, `/crispr/`); add new ones the same way.
  `hub/converters/` turn source files into the ATHENA viewer format (`convert.py` dispatches;
  `rds_export.R` reads R objects; `atac_to_viewer.py` builds accessibility tracks).
  `hub/web/` is the page source (TypeScript, esbuild): `./vizhubctl build` → `hub/static/`.
- `workbench/` (standard library, `workbench/server.py` on 127.0.0.1:8896, `vizhub-workbench.service`): Omics Workbench at
  `/workbench/` — downloads, bulk and Cell Ranger / Seurat jobs run detached on the chosen lab server in the person's
  account, and the servers' load (admin page Servers tab). See [workbench/AGENTS.md](workbench/AGENTS.md).
- Gateway: THOR's administrator purged `apache2` on 2026-11-12 (`apt purge apache2 …`, account eric) after Stanford's
  security scan flagged CVE-2026-119618 (mod_http2 RCE; fixed in Apache 2.4.71; THOR had 2.4.58). Our `apache.conf.in`
  never loads mod_http2, but the scan goes by the package version: reinstall Apache only at 2.4.71 or later and with
  the administrator's agreement. `VIZHUB_GATEWAY=auto` then runs
  `gateway/gateway.py` (Python, the same routes as `apache.conf.in`, keep both in step). It must keep adding
  X-Forwarded-For and dropping a client's X-Omics-Internal: a backend takes a request from 127.0.0.1 without the first and
  with a second signed for that backend for another's own call, which nothing limits (`auth/sessions.py`; until 2026-12-28
  the address alone was enough, so every local user was signed in). Never let a client's bytes reach a backend unparsed
  (two such holes were closed on 2026-12-16/17).
  Port 8892 is Omics Studio's alone since 2026-12-28 (the user's choice): THOR's JupyterLab is no longer behind the
  gateway (`VIZHUB_JUPYTER_PORT` empty); it listens on 127.0.0.1:8891 by its own `~/.jupyter/jupyter_lab_config.py` and
  the user reaches it by SSH port forwarding. Never route it through the gateway again without the user's word.
  The WebSocket tunnel (`tunnel`) is for the JupyterLab catch-all route only, only for a GET with `Upgrade: websocket`
  and no Content-Length / Transfer-Encoding, and relays bytes only after JupyterLab answered 101 (any other answer is
  relayed as one response, then closed); never tunnel another route. Open point: `apache.conf.in`'s Jupyter WebSocket
  rewrite (`RewriteCond %{HTTP:Upgrade} =websocket` with `RewriteRule ^/(.*)$ ws://…`) still matches any path, not
  only JupyterLab's, and was never tested (no Apache on THOR): limit it to the JupyterLab route before Apache is used
  again. Bodies are framed strictly (`request_body`): Content-Length with Transfer-Encoding, differing or non-numeric
  Content-Lengths, a Transfer-Encoding other than `chunked` or a bad chunk answer 400 and close the connection; a body
  (also a GET's) is forwarded re-framed with the gateway's own length, and every backend request carries
  `Connection: close` (one request per backend connection), so a body a backend leaves unread is never read as
  another request. A client's X-Forwarded-Host, -Server, -Prefix and X-Remote-User are dropped (the gateway sets the
  first three itself, -Prefix only for `/genome-canvas/`); a client's X-Forwarded-For is kept with the client's
  address appended. Tests: `workbench/tests/test_gateway.py` (`python3 -B -m unittest discover -s tests` in
  `workbench/`, CI's workbench job); keep them passing. The lab dashboard (User-Agent `LabDashboard`, 10.130.73.73)
  checks the site every few seconds and is left out of the access log (`QUIET_AGENTS` in gateway.py,
  `SetEnvIf … quiet` in apache.conf.in; the user's wish, 2026-11-16).
- `auth/` (standard library, `auth/server.py` on 127.0.0.1:8895, `vizhub-auth.service`): sign-in (`/auth/`) and the admin
  page (`/admin/`); every backend checks the session cookie with `auth/sessions.py` while `VIZHUB_SIGN_IN=on`. See
  [auth/AGENTS.md](auth/AGENTS.md): never turn it off or open a route without the user's word.
- `alphagenome/` (standard library, `alphagenome/server.py` on 127.0.0.1:8897, `vizhub-alphagenome.service`): AlphaGenome at
  `/alphagenome/`, started on demand on FREYA's GPUs (restricted SSH key, tunnel, idle stop) and serving the lab's
  AlphaGenome Atlas (`~/baldar/alphagenome`, basePath `/alphagenome`), which also scores variants with the lab's ChromBPNet
  models (WashU, IGVF13, CZI; 2026-12-04); see [alphagenome/AGENTS.md](alphagenome/AGENTS.md).
- `great/` (standard library, `great/server.py` on 127.0.0.1:8894, `vizhub-great.service`): GREAT region set enrichment at
  `/great/`; see [great/AGENTS.md](great/AGENTS.md). Its workspaces and server files are Genome Canvas's.
- The home page groups the tools (`hub/web/pages/hub.html`, `.tool-group`): *Genome and regions* (Genome Canvas,
  GREAT, AlphaGenome), *Omics Canvas: single-cell, spatial and CRISPR screens* and, below them, *Omics Workbench*; a new tool joins a group or gets its own. Service cards
  (Genome Canvas, GREAT) show online / offline from `hub/config.json` `services` (written by `./vizhubctl configure`);
  AlphaGenome's card shows running / start on demand (`/alphagenome/health`). The CRISPR screen viewer is called the
  **Perturb viewer** (renamed 2026-11-20, the user's choice; its address stays `/crispr/`).
- `desktop/OmicsWorkbenchDesktop/`: the Omics Workbench app (same build as Omics Canvas's; notifications when jobs end,
  Dock badge of running jobs; it was written without a Mac: the first macOS CI build is its first compile).
- `desktop/OmicsCanvasDesktop/`: Objective-C AppKit + WKWebView app (only compiles on macOS; CI builds it).
  `desktop/Shared/OCConnection.{h,m}` (compiled into the Omics Canvas and Omics Workbench apps): server, port and optional SSH port forwarding
  (password in the Keychain, handed to ssh by the app itself as `SSH_ASKPASS`); `macos-connection.yml` tests it
  against the runner's own SSH server.

## Rules

- **Permissions of the checkout** (since 2026-11-13): owned by `quanyiz:quanyiz` and writable by nobody else (`go-w`),
  `state/auth/` (sessions, access passwords, `internal.key`) and `state/alphagenome/` (FREYA's SSH key) 700 with their
  files 600,
  `state/workbench/settings.json` 600. The lab's `/nfs` is 777, and a recursive `chmod 777` there on 2026-12-23 opened
  this checkout, the sign-in database and the SSH key to everyone; that is why it moved to the home folder. Never move
  it back to `/nfs`, never `chmod 777` here, and keep nothing private on `/nfs`. The unit templates set `UMask=0022`
  (systemd's user manager gives 0002) so files the services write stay go-w. Check with
  `find . -perm /022 ! -type l | wc -l` (0).

- **Users' conversions run inside `vizhub-hub`.** Before `./vizhubctl restart hub`, check
  `GET /hub/api/jobs` (with the user's `X-Vizhub-Workspace`) — a restart interrupts them; they resume from
  their checkpoints, but the step in progress is redone. Web-only changes need no restart (`./vizhubctl build`).
  Being on THOR is not enough to ask the hub: `python3 auth/sessions.py internal-header hub | curl -s -H @- -H
  "X-Vizhub-Workspace: <id>" http://127.0.0.1:8893/hub/api/jobs` (as the site's account; by the pipe, because other
  users can read a command's arguments).
- **Restart the hub, Genome Canvas and GREAT together** when the signature of their calls comes or changes
  (`auth/sessions.py`; first with the 2026-12-28 fix): a new Genome Canvas answers an old hub or GREAT 401, and they then
  know no workspaces. Every backend keeps the old rule until it is restarted: AlphaGenome too, and the gateway.
- **Workspaces** are chosen in one window everywhere: `genome-canvas/workspace-chooser.mjs` (the hub's
  `common.ts` and GREAT import it from `/genome-canvas/`; keep its `?v=` the same in all of them). It also opens by
  itself (no workspace in Genome Canvas, access-password sign-ins), holds the manager (hide / restore Home, delete
  manual) and tells the other open pages about a change (they follow: hub pages and GREAT update, Genome Canvas
  reloads). Genome Canvas's workspace page is the manager only (the user's decision, 2026-11-06).
- **Who may delete or overwrite** (the user's rule, 2026-12-22; by the sign-in, checked on the server, the pages only hide
  the buttons, by flags on each item: `mayEdit`, `mayChange`, `mayHide`, …): the shared access password adds, but deletes,
  hides, renames and replaces nothing (it may take a dataset off a list and cancel or continue a conversion); a THOR
  account only **its own**; administrators everything; without sign-in, and for internal calls, nothing is limited.
  - *Its own* content (Favorites, tracksets, shared tracks, datasets, shared entries, scores, GREAT analyses, conversion
    records): the account that made it — `account` (`startedBy` on a job), recorded by the server from the sign-in, never
    from a request, never sent to the pages — or whose **workspace** it is in: the Home of that name, or a manual one it
    created (`creator`, which Genome Canvas tells the hub and GREAT only; a workspace not known is nobody's). Content
    without either: administrators only. A name taken by someone else's is refused, another name is free.
  - *Files*: a conversion's belong to who converted it (`convertedBy`) or owns the source file: deleting them, converting
    again. An interrupted one is also continued by who began it (`started` in `library.json`) or whose workspace has it.
  - *Reports* are kept per data folder, for everyone with the screen: who linked it, or who has the screen in their own
    workspace and converted it (or owns its source).
  - *Workspaces*: deleted by their creator, hidden / restored by the Home's own account.
  - A new route that destroys something checks it too: hub `require_own` / `may_delete_files` / `may_convert`, Genome
    Canvas `refuse_change` / `may_manage`, GREAT `may_delete`; it records the maker of what it creates.
- Datasets and jobs belong to a Genome Canvas workspace (`owner`); never list, rename or delete another
  workspace's datasets. Removing a dataset deletes files only in folders the hub generated (`*.vizhub/`).
  The exception by design is the shared library (`state/library.json`, the "Shared datasets" dialog in
  `hub/web/src/shared.ts`, opened from every viewer and dataset page; `/<viewer>/#shared` opens it): every dataset any
  workspace loaded, converted or combined, keyed by folder (`combined:<id>` for combined ones), listed for everyone
  and added to a workspace with `/hub/api/library/add` (a combined one becomes a copy with `fromLibrary`). Its entries
  follow the files (`library_sync`): call `record_library(d)` whenever a dataset is created or changed. Genome
  Canvas's counterpart is the `shared_tracks` table (files loaded from shared data roots, never Home folders).
- Combined datasets (`combined: true`, `root: "combined:<id>"`) exist only in `state/registry.json`: each slide has its
  own `root` (a slide folder of another dataset). Use `slide_dir()` for slide folders, never `root / dir`.
- CRISPR screen reports (HTML pages opened from the explorer) are kept per data folder in `state/reports.json`
  (`add` / `hide` lists) and also found next to a screen's source (`found_reports`); `/hub/api/reports/<id>/…` serves
  a report's own folder only.
- Gene programs (2026-12-10): every screen whose reports (added or found) include a PerturbNMF program viewer
  (`program_viewer.html` with `const PROGRAMS` / `const META`) shows under each target the programs it changes, read
  from that page (`hub/program_reports.py`: the regulator volcanoes and the report's own significance flag), linked to
  `#program-N` there. Not tied to one dataset: link the report to the screen and it appears.
- Other analyses of a screen and short program names: `state/screen-links.json`, keyed by the screen's data folder like
  `reports.json` (format in `hub/server.py`, "screen links"; read again when it changes, no restart), served by
  `/hub/api/screen-links/<dataset>/<sample or _>/…` (open like `/hub/api/data/`). The 971-gene HCASMC screen: SCEPTRE ·
  IGVF (default) and Mixscale (`/nfs/baldar/quanyiz/SplitPool/Large/Markers/gene.vizhub`, from `…/Markers/gene`, whose
  log2FC is control vs perturbed: negated); program names in `state/program-names/hcasmc-serumfed-k50.json` (short names
  combining the Excel's annotation_TQ, annotation_QZ and AI_Annotation, the same as the public Perturb Atlas,
  QuertermousLab/perturb-atlas; edit them there, no restart). Without a names file the report's own labels are shown.
- Module scores (`hub/module_score.py`): rank caches in `state/module-cache/<folder key>-<assay>/` (rebuilt when
  `expr.bin` changes; safe to delete), saved scores in `state/module-scores/<folder key>/` (index.json + `<id>.f32`;
  user data — keep). The folder key is the slide folder's path, so every dataset of that folder shares them.
- Expression export and plots (`hub/expression.py`, `hub/web/src/expression-panel.ts`): `/hub/api/datasets/<id>/matrix`
  streams files (dense tables are capped at `DENSE_MAX` values; Matrix Market has no cap), `/distribution` returns
  densities that the page draws as SVG. Both are open like `/hub/api/data/` (no workspace check). Tests:
  `python -m unittest discover hub/tests` (also run in CI).
- Never delete or overwrite source data on `/nfs`; conversions write to `<source>.vizhub/` next to it.
- Exported figures (PNG / SVG / PDF of the viewers, plots and Genome Canvas) are set in Arial (the user's rule). Every
  figure saves as PNG, SVG and vector PDF (the user's request, 2026-11-20): `genome-canvas/figure-export.mjs` converts
  the SVG (the hub's `figureBlob` in `common.ts`, GREAT and Genome Canvas load it); the spatial / single-cell plot's SVG
  is `Viewer.figureSvg`; Workbench's R figures are written three times (`draw_figure` in `workbench/scripts/sc_analysis.R`).
- Interface type (the user's choice, 2026-11-13): everything in the system font — text, buttons, tables (`--font:
  system-ui, …`: San Francisco on a Mac, Segoe UI on Windows, PingFang / Microsoft YaHei for Chinese) and headings
  (`--heading-font: var(--font)`, at weight 600-650) — also in the Mac apps' native parts (`GCUIFont`, `GCHeadingFont`:
  `systemFontOfSize:weight:`). Tried and dropped the same day: Manrope text with Fraunces, then Anthropic Serif, headings,
  and Anthropic Serif text. Manrope and Fraunces files stay (the Mac apps bundle them, the pages no longer load them);
  Anthropic Serif (proprietary) is no longer served (`state/fonts/` is unused; never commit that face). Monospace stays
  JetBrains Mono, exported figures Arial.
- Icons: Omics Studio `hub/web/pages/studio.svg` (home page, the "Omics Studio" button, sign-in and admin), Omics Canvas
  `favicon.svg` (the viewers, its Mac app), Omics Workbench `workbench.svg` (its pages, its Mac app), Genome Canvas and GREAT
  their own.
- Data colors in the viewers are data: change the interface theme tokens (`hub/web/src/theme.css`,
  Genome Canvas's Nord palette), not dataset colors.
- Commit identity (repo config): `Genome Canvas Contributors <genome-canvas@users.noreply.github.com>`.
  CI (`.github/workflows/ci.yml`) runs Genome Canvas's `npm test` and builds/type-checks the hub.

## Documentation

[docs/TUTORIAL.md](docs/TUTORIAL.md) is the user guide; its screenshots (`docs/images/`) show **public data only**
(the repository is public). Web shots: a temporary workspace on THOR with public datasets, headless Chromium. Mac app
shots: `.github/workflows/docs-screenshots.yml` (push a `docs-shots-*` branch) runs a test server on the macOS runner
with public 10x data (`gateway/dev_gateway.py` stands in for Apache) and uploads them as an artifact.

## Releases

A `v*` tag builds the three Mac apps for Apple Silicon only (arm64; Intel builds were dropped at the user's request on
2026-11-05) (`.github/workflows/release-macos.yml`) and publishes `GenomeCanvasDesktop-macOS-arm64.zip`,
`OmicsCanvasDesktop-macOS-arm64.zip` and `OmicsWorkbenchDesktop-macOS-arm64.zip` (fixed names: README download links use `releases/latest/download/`). The release
page shows `RELEASE_NOTES.md`, which holds only the first-launch `xattr` note (the user wants it short); what changed
is in each app's own notes (`genome-canvas/macos/GenomeCanvasDesktop/RELEASE_NOTES.md`, `desktop/OmicsCanvasDesktop/RELEASE_NOTES.md`, `desktop/OmicsWorkbenchDesktop/RELEASE_NOTES.md`). Before tagging: bump `CFBundleShortVersionString` /
`CFBundleVersion` in the apps' `Resources/Info.plist` files (Genome Canvas's version is also asserted in
`genome-canvas/tests/test_macos_desktop.py`), and update the apps' `RELEASE_NOTES.md`. Push a `mac-ui-*` branch to get window
screenshots of the apps (`macos-preview.yml`) before releasing interface changes; it also starts Genome Canvas
from a `genomecanvas://` link (`link/` screenshots). The apps only compile on macOS: push the branch before tagging
any change to `main.m`. Note `NSURL.path` drops a trailing slash (match `NSURLComponents.path`), and a link that
launches an app arrives in `application:openURLs:` before `applicationDidFinishLaunching:`.
