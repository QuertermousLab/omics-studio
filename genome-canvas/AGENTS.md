# Genome Canvas — guide for agents and new sessions

Read this before changing anything. It records where the project runs, how to
develop and release it safely, and decisions the maintainer has already made.
User-facing documentation is in `README.md` and `macos/GenomeCanvasDesktop/README.md`.

## What it is

A LAN genome browser built on IGV.js 3.8.5 (`vendor/igv.min.js`) with a
dependency-free Python 3.8+ backend (`server.py`) and a native macOS client
(`macos/GenomeCanvasDesktop`, Objective-C/AppKit + WKWebView). No build step for
the web app: plain HTML, CSS and ES modules.

| Path | Role |
| --- | --- |
| `server.py` | HTTP server: static files (whitelist `STATIC_FILES`), `/data/` byte ranges, `/api/*` (workspaces, files, tracks, hubs, rsID, LD, profiles, sessions), gzip, bundled fonts |
| `workspace_store.py`, `resource_cache.py` | Workspace SQLite store; reference-genome cache and in-memory file cache |
| `index.html`, `styles.css`, `app.js` | Web UI; `app.js` also exposes `window.GenomeCanvasDesktop` for the Mac client |
| `track-colors.mjs`, `signal-style.mjs`, `annotation-style.mjs`, `hic-heatmap.mjs`, `manhattan-style.mjs` | Track coloring and custom IGV renderers |
| `canvas-theme.mjs` | Canvas chrome palette for light/dark and the dark-mode canvas adapter |
| `alphagenome.mjs` | AlphaGenome in Genome Canvas: the track library's AlphaGenome button beside GREAT and the panel it opens below (closed when the page opens; start / stop through `/alphagenome/studio-api/`, AG1 / AG2, cell type, outputs, Predict this view) and the stage's **AG predict** (rsID → 131,072 bp window, REF / ALT overlay + ALT − REF tracks). Predictions are in-memory wig tracks flagged `genomeCanvasAlphaGenome`, left out of saved views and share links (`currentProfileState`). Hidden without Omics Studio's `/alphagenome/` (This Mac mode); hg38 only. The Mac app (1.11.0 and later) hides the rail and stage chrome: its native **AlphaGenome** button (beside GREAT) and **AG predict** call the bridge's `openAlphaGenome` (the panel as a non-modal floating dialog) and `openAlphaGenomePredict`, enabled from the snapshot's `alphaGenome` ({available, phase, canPredict}). See `../alphagenome/README.md` |
| `public-hubs.mjs`, `highlights.mjs`, `reference-resources.mjs` | Hub catalog, highlights, cached reference URLs |
| `workspace-chooser.mjs` | Omics Canvas's workspace chooser and manager for every module (hub pages and GREAT import it from here, `?v=` identical everywhere: `tests/test_workspace_chooser.py`); cross-page sync (`watchWorkspace`). The workspace gate in `index.html` is only the manager now |
| `liftover.py` | Genome build of a track file from its header or name (`detect_build`, run on every `/api/track`, ~5 ms) and liftover of regions/files with UCSC liftOver and CrossMap (external programs; the module stays standard-library only) |
| `locuscompare.py`, `locuscompare.mjs` | LocusCompare: `/api/locuscompare*` matches a GWAS track's variants with one tissue's eQTLs (tabix), picks the lead and gets LD (plink2 on `ldReferenceHg19` + its `panel`); the module draws the figure (SVG). Opened from GWAS track menus (`installLocusCompareMenus` wraps IGV's `trackMenuItemList`), SNP popups and the rail button next to Liftover (in the Mac app a native button and **File → LocusCompare…** call the bridge's `openLocusCompare`). The GWAS β is the effect of the eQTL's alt allele (`orient_beta`: the same, swapped or complemented alleles; A/T and C/G SNPs read as forward strand and flagged `ambiguous-strand`; indels as written); when the alleles cannot tell (an rsid-only match with other alleles, no alleles, no β) `beta1` is null and the file's value stays in `beta1Raw`, shown as "β in file … (effect allele unknown)" and exported as `gwas_beta_in_file` |
| `tools/` | Offline data prep: reference cache, GWAS LD precomputation, GTEx eQTL download (`fetch_gtex_eqtl.py`) and conversion (`gtex_parquet_to_eqtl.py`), GWAS Catalog files as GWAS tracks (`gwas_catalog_to_track.py`); `fetch_external_data.py` runs them all for a new server (plus GENCODE genes, UCSC chains, 1000 Genomes LD) and fills in missing config keys — keep its URLs and the README's External data table current when a source changes |
| `deploy/` | examples for running Genome Canvas on its own (system service, nginx); on the lab server the units and gateway come from the root `vizhubctl` |
| `vendor/fonts/` | Manrope, Fraunces, JetBrains Mono (woff2, SIL OFL) |
| `macos/GenomeCanvasDesktop/` | `Sources/main.m`, `build.sh`, `Resources/` (Info.plist, icon, `Fonts/*.ttf`), `RELEASE_NOTES.md` |

## Where it runs

- **Repository:** https://github.com/QuertermousLab/omics-studio (renamed from `genome-canvas`
  on 2026-10-12; GitHub redirects the old URL), branch `main`. Genome Canvas is the `genome-canvas/`
  folder; the repository root also holds the Omics Canvas hub and its Mac app (see `../AGENTS.md`).
  CI and release workflows are in the root `.github/workflows/`.
- **Production server ("thor"):** `quanyiz@171.65.68.140`. It serves
  `http://171.65.68.140:8892/genome-canvas/` from `~/baldar/vizhub/genome-canvas`
  (`/nfs/baldar/quanyiz/vizhub` is the repository checkout and the live deployment; the old
  `~/baldar/IGV` symlink was removed on 2026-10-15). Any file changed there is served immediately.
- Backend: user systemd unit `genome-canvas.service` (127.0.0.1:8000), generated by `../vizhubctl` from
  `../deploy/systemd/genome-canvas.service.in`. Gateway: `vizhub-gateway.service` (alias `genome-canvas-gateway.service`;
  Apache on 0.0.0.0:8892 with `../gateway/apache.conf`, generated from `apache.conf.in`: `/genome-canvas/` → backend, `/great/` → GREAT (`../great/`), `/` (the home
  page), `/hub/`, `/spatial/`, `/single-cell/`, `/crispr/` → Omics Canvas, everything else → JupyterLab on 8891).
  Manage with `../vizhubctl status|restart canvas|logs canvas` (or `./genome-canvasctl`).
- Lab config `genomecanvas.config.json` is **not** in git (data roots, dbSNP
  path `dbSnpHg38`, 1000 Genomes LD panel `ldReferenceHg19`). Its `./data` root pins
  `"id": "8b314e678286"` (the id of the old `~/baldar/IGV/data` path) so share links made before
  the move keep working — never drop it. Runtime state lives in `.genomecanvas/` (workspaces.sqlite3,
  sessions = share links, profiles = Favorites) and must never be deleted or committed. A Favorite with
  `"shared": true` is listed for every workspace (`/api/profiles` → `shared`; changed only in its workspace, by who
  saved it, whose workspace it is, or an administrator: `may_change`, see "Who may delete or overwrite" in `../AGENTS.md`).
  Tracksets live in the `tracksets` table of `workspaces.sqlite3` (members are files in shared data roots, never
  Home folders; "overlay" sets load as one IGV `merged` track). `data/` is not in git: it holds the lab's local
  tracks, `data/ENCODE/hg38/Layered_H3K27ac/` (UCSC's 7 ENCODE H3K27ac bigWigs, the "Layered H3K27ac (ENCODE)"
  trackset), `data/eQTL/` (LocusCompare: `GTEx_v11_signif/` converted from
  `~/General_Use_Data/GTEx/GTEx_Analysis_v11_eQTL`, `genes.gencode_v39.hg38.tsv`; the GTEx v8 / v10 all-pairs files are in
  `/nfs/boz/General_Use_Data/GTEx/GTEx_v8_eQTL_all_pairs/` and `GTEx_v10_eQTL_all_pairs/` (v10: release 8 beta
  parquet kept next to the converted `.all.tsv.gz`), the live config's `locusCompare.eqtl` dirs),
  `CAD_Aragam2022.hg38.gwas.gz` (GWAS Catalog GCST90132314), `data/liftover/chains/` (UCSC chain files hg19↔hg38,
  mm10↔mm39) and converted files
  (`data/liftover/<build>/<key>/`, reused while the source is unchanged; `private/` for Home-folder sources).
- Other lab machines (e.g. cvmed-loki) see the same NFS directory but have **no
  SSH key for thor** and cannot reach port 8892. Give the user commands to run on
  thor. Gateway logs are in `../gateway/logs/`.
- Temporary deployment while thor is down (see README "Running Temporarily on
  Another Server"): `./start.sh --host 127.0.0.1 --port 8000` plus an SSH tunnel.
  Stop it before thor resumes, because both would write the same SQLite database.

## Development workflow

1. **Do branch work in a separate worktree,** not in the live NFS checkout:
   `git worktree add /tmp/<dir> -b <branch>`. Commit small fixes on `main` only
   when they are ready to go live.
2. Commit identity for this repo: `Genome Canvas Contributors
   <genome-canvas@users.noreply.github.com>` (set in the repo config; do not use a
   personal email). The NFS checkout (repository root `/nfs/baldar/quanyiz/vizhub`) needs
   `core.fileMode false` (files are 0777 on NFS); set it on each new machine.
3. Run `npm test` in `genome-canvas/` (Python unittest + Node test runner, offline). CI runs the same
   suite on Python 3.8 / Node 20, so keep Python syntax 3.8-compatible.
4. Push `main`; the NFS checkout on thor needs `git pull` (or work directly in it
   for live fixes). **Restart the backend on thor after any `server.py` change**
   (`./genome-canvasctl restart`). Example: the old process answered unknown new
   paths with HTTP 409, the module graph failed, and the workspace list looked
   empty.

### Rules when changing the web app

- **Cache busting:** versioned assets are served `immutable` for a day. When
  editing `app.js`, `styles.css` or a module, bump its `?v=` everywhere it
  appears: the `<link rel="modulepreload">`/`<script>` tags in `index.html`, and
  the import specifiers in `app.js` and the modules (`canvas-theme.mjs` is
  imported by several). The preload `href`s must match the import URLs exactly.
- **New static file:** add it to `STATIC_FILES` in `server.py`, to
  `build.sh`'s `LocalBackend` list (the Mac app bundles the web app), and to the
  `Dockerfile` if needed. Then extend the tests that assert these lists.
- `server.py` must stay standard-library only.

## Decisions already made (do not revisit without asking)

- **GREAT** is its own module, `../great/` (its own server, `vizhub-great.service`, at `/great/`); Genome Canvas only
  links to it (button and track menu, shown when `/great/api/health` answers). See `../great/AGENTS.md`.

- **`/data/` serves an allow-list** (since 2026-12-16; before, any signed-in user could read the sign-in database and
  server settings through it). `servable_data_file` in `server.py` serves a file only when its name or its symlink
  target's name ends in one of `TRACK_SUFFIXES`, `INDEX_SUFFIXES` or `REGION_TABLE_SUFFIXES` (any case), and refuses,
  for the path and its symlink target alike, database names (`DATABASE_FILE`: `.sqlite`, `.sqlite3`, `.db`, their
  `-wal` / `-shm` / `-journal`, also compressed), a dot-file or dot-folder below the data root (any dot part of a
  target outside it) and anything in `private_state_paths()`: `STATE_DIR` (`.genomecanvas/`: sessions, profiles,
  `workspaces.sqlite3`), `genomecanvas.config.json`, the checkout's `state/`, `deploy/site.env`, `hub/config.json`
  and the sign-in folder (`OMICS_CANVAS_AUTH`). A refused file answers the same 404 ("Data file not found") as a
  missing one; types outside `SAFE_DATA_CONTENT_TYPES` go out as `application/octet-stream`. LocusCompare uses the
  same check. Add a new track or index format by extending the suffix lists, never by loosening the check; tests
  `test_data_serves_every_track_index_and_region_table_format` and `test_data_refuses_…` in `tests/test_server.py`.
  Still open, pending the user's decision: GREAT reads region tables through `/data/`, so any `.csv`, `.tsv`, `.txt`
  (and their `.gz`), `.xls`, `.tab`, `.zip`, `.bz2` or `.gz` file under a data root stays readable by signed-in users.

- **Track colors never change** in any theme (the user's firmest constraint).
  The only exception the user approved: in dark mode, neutral dark-gray
  features such as RefSeq genes `rgb(69,74,72)` draw light gray (`liftedFeature`
  in `canvas-theme.mjs`). Colored tracks and ideogram bands are untouched.
- **Themes:** Nord "Snow Storm" light (`:root` in `styles.css`) and Nord "Polar
  Night" dark (`html[data-theme="dark"]`), following the OS with a manual toggle
  (saved in `localStorage` key `genome-canvas:theme`). Dark track canvas `#2e3440`.
  **No bright blue and no purple** in the interface.
- **Fonts:** the system font for text and headings (`--font: system-ui, …`, `--heading-font: var(--font)`; Manrope
  and Fraunces until 2026-11-13, still bundled), JetBrains Mono (loci, code), in both themes and in the Mac app (native
  text: `GCUIFont` / `GCHeadingFont` = `systemFontOfSize:weight:`).
- **Layout:** classic: top bar, left track library, canvas toolbar row.
- **Exported figures are set in Arial** (the export rewrites IGV's fonts with `arialFonts`; LocusCompare and the hub's
  plots draw in Arial). Asked by the user on 2026-11-02, for every image export.
- **Every figure exports as PNG, SVG and vector PDF** (the user's request, 2026-11-20): `figure-export.mjs`, shared by
  this page, GREAT and the hub (both load it from `/genome-canvas/`; keep its `?v=` the same everywhere).
  `svgToPdf` is our own SVG -> PDF writer (no library): shapes, paths, clip paths, opacity, text (ArialMT / Arial-BoldMT
  not embedded, with Arial's widths; Symbol for Greek and math; sub/superscript digits drawn small), embedded images.
  Test a change with `tests/test_figure_export.mjs` and by rendering the PDF (`gs -sDEVICE=png16m`).
- **Export uses the light palette on a transparent background** regardless of theme
  (`exportView` switches to `LIGHT_CANVAS` around `toSVG`; `transparentBackground` turns the SVG backdrop and
  full-width white track clears into `fill="none"`, keeping small label halos). Changed from a white
  background at the user's request on 2026-10-12.
- **Logo:** `public/favicon.svg` (signal peak + gene row on a teal tile);
  `macos/.../GenomeCanvas-1024.png` is rendered from it.
- The user approved publishing the lab's internal paths and server address in the public repo.
- Show the user visual options (screenshots) before large UI changes; they
  choose from candidates.

## Dark-mode canvas internals

IGV.js paints its ruler, axes, labels and ideogram outline in hard-coded black,
and clears feature tracks and axis columns with white. `installDarkCanvasAdapter()`
(called at the top of `app.js`, before IGV draws) patches
`CanvasRenderingContext2D` so that, in dark mode only:
- near-black neutral text and strokes become light;
- full-width white clears and white axis/sample-column backgrounds become the
  canvas color;
- neutral gray features are lifted.

Renderer-owned chrome (LD legend, Hi-C cells) reads `canvasTheme()` and is drawn
inside `withoutCanvasAdapter()`. IGV's HTML (track labels, menus, drag/gear
columns) is themed through `.genome-canvas-dark` CSS in `TRACK_REORDER_CSS` in
`app.js`. Covered by `tests/test_canvas_theme.mjs`.

## Export pipeline

`exportView(format)` in `app.js` works in four steps (PNG, SVG and PDF share 1-2):
1. `browser.toSVG()`: IGV redraws every track into an SVG context, one element per shape.
2. Read the size from the root `<svg>` tag (`svgRootSize`; do not `DOMParser` the whole document).
3. PNG: rasterize the SVG at 2x and encode it. SVG: save the text. PDF: `svgToPdf` (`figure-export.mjs`).
4. Save it as a download (the Mac app's save panel).

Steps 1 and 3 run on the main thread and scale with the **number of SVG
elements**, so a renderer that draws thousands of shapes must not emit them as
vectors during export:
- Detect export with `typeof context.getSerializedSvg === "function"`.
- Paint into a 2x offscreen canvas, then call the 5-argument
  `context.drawImage(canvas, x, y, width, height)`. That form embeds the canvas
  at full resolution; other forms downscale it.

`hic-heatmap.mjs` does this (`rasterContextFor`). A 2 Mb Hi-C view went from
38,873 paths and 10.2 MB of SVG to one image, and click-to-download dropped
from 3.5 s to 0.7 s with pixel-identical output (`tests/test_hic_heatmap.mjs`
covers it). Other rules:
- Export swaps the canvas palette to `LIGHT_CANVAS` only around `toSVG` and
  restores it without a repaint, since the screen is not redrawn. The PNG background is transparent.
- The buttons are disabled while an export runs.

To profile export, use the Playwright setup below. In `addInitScript`, wrap
`window.igv.createBrowser` to capture the IGV browser object, then time
`toSVG`, the SVG decode, and `toBlob`. For a per-track breakdown, replace the
other track views' `renderSVGContext` with a no-op and call `toSVG` once per track.

## macOS client

- AppKit code (`Sources/main.m`) **only compiles on macOS**. Without a Mac, push a
  branch named `mac-ui-*`: the **macOS UI preview** workflow builds the app,
  launches it in This Mac mode with `GENOME_CANVAS_SNAPSHOT_DIR`, and uploads
  `window-light.png` / `window-dark.png` as artifact `macos-ui-preview-genome-canvas`
  (`gh run download <id> -n macos-ui-preview-genome-canvas`). `server/` has the same window in server mode
  (`GENOME_CANVAS_SNAPSHOT_SERVER`, a test `server.py` on the runner) and `shared-tracks-dark.png`, the
  dialog opened by the sidebar's Shared tracks card. Review them before merging.
- The palette is defined with `GC_COLOR(...)` macros that mirror the CSS tokens.
  Custom controls (`GCButton`, `GCCardButton`, `GCTrackRowView`, `GCFillView`)
  draw in `drawRect:` so they follow appearance changes and render in snapshots.
- AppKit flips an `NSButton`'s `state` on every click, even for momentary
  buttons. `GCButton` therefore draws the selected look only when `showsState`
  is set: Highlight and the This Mac/Server segments set it; Export, Zoom and
  Clear do not. Hover tracking uses `NSTrackingActiveInActiveApp` so buttons
  un-hover while a sheet (e.g. the PNG save panel) is key. The preview snapshot
  clicks `ZoomInButton` before capturing so a regression shows up in the screenshots.
- Appearance: `NSUserDefaults` key `GenomeCanvasAppearance` (`light`/`dark`,
  absent = system). The native app pushes the effective theme to the web canvas
  via the `setTheme` bridge method.
- `normalizedURL` adds `/genome-canvas/` to bare LAN addresses but must not for
  loopback (`127.0.0.1`). The bundled backend is served at `/`. Breaking this caused 1.5.0's
  This Mac 404.
- **Release:** bump `CFBundleShortVersionString`/`CFBundleVersion` in
  `Resources/Info.plist` and the version asserted in `tests/test_macos_desktop.py`,
  update `RELEASE_NOTES.md` (keep the `xattr -dr com.apple.quarantine`
  section; a test enforces it), merge to `main`, then push tag `vX.Y.Z`.
  `release-macos.yml` builds the arm64 archive (Apple Silicon only; no Intel builds) and publishes it.

## Verifying web UI changes

There is no browser on the servers. To screenshot: install Playwright and
Chromium in a temporary directory (`npm i playwright` then
`npx playwright install chromium`), run `python3 server.py --host 127.0.0.1 --port 8000`
against the NFS checkout (it shares the live `.genomecanvas` state, so stop it
afterwards), set the cookie `genome_canvas_workspace` to a workspace id from
`/api/workspaces`, and capture both themes with `colorScheme: "light"|"dark"`.
Wait for the selector `#viewer-loading.hidden` with `state: "attached"`.

## History

The current macOS release is **1.5.2**. Check
`gh release list -R QuertermousLab/genome-canvas` for anything newer.

- **2026-10-07:** web UI redesigned (Nord themes, fonts, logo, dark canvas,
  gzip/scandir/preload performance work). The NFS copy, which had diverged from
  GitHub, was merged into the repo and turned into a git checkout. Released 1.5.0.
- **1.5.0's This Mac mode is broken** (404).
- **1.5.1:** fixes This Mac mode and brings the Nord redesign to the native app.
- **2026-10-08, 1.5.2:**
  - PNG export about 5x faster on dense views (Hi-C rasterized in exports; see
    "PNG export pipeline"). This web change was live on thor right away and needed no restart.
  - Mac toolbar buttons no longer stay looking selected after a click.
- Untracked items that were intentionally left in place:
  - `node_modules/`: only needed for `npm run vendor:update`.
  - Gateway logs are in `../gateway/logs/` (truncate them rather than delete them; Apache keeps them open). The retired
    standalone gateway's logs in `.genomecanvas/apache/` were deleted on 2026-10-15.
  - `data/.claude/` was deleted at the user's request on 2026-11-03 (it only held a stale permission).
- **2026-10-12, 1.6.0:** the repository became Omics Canvas (Genome Canvas moved to
  `genome-canvas/`, history kept); transparent PNG export; pinned data-root ids; link to the
  Omics Canvas home page on the lab server. Released together with Omics Canvas 1.0.0.
