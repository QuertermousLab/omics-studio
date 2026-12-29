# AlphaGenome in Omics Studio

`/alphagenome/` opens the lab's local **AlphaGenome** deployment: the model on FREYA's two L4 GPUs and its web
browser, **AlphaGenome Atlas**. It shows predicted accessibility, histone marks and RNA, variant effects (REF / ALT /
Δ) and JASPAR motifs, with the coronary smooth muscle (CL:0002592) models. The model does not run all the time. Whoever
needs it presses **Start**. It stops by itself after an hour without predictions, and **Stop** frees the GPUs at once.

AlphaGenome itself lives in `~/baldar/alphagenome` (its own project, the same path on THOR and FREYA). Its
`deploy/README.md` covers the workers, the proxy and the Atlas, and how to use them with an SSH tunnel. This folder
holds only Omics Studio's side of it.

## Addresses

| Address | What |
| --- | --- |
| `/alphagenome/studio/` | Start and stop, the GPUs' memory and the other programs holding it, why a start or a prediction failed, who started it and who uses it |
| `/alphagenome/` | AlphaGenome Atlas while the model runs; otherwise the control page |
| `/alphagenome/studio-api/status` | `GET`: the state as JSON |
| `/alphagenome/studio-api/start`, `/stop` | `POST`; `{"force": true}` (administrators) stops it while batch jobs use the model |
| `/alphagenome/health` | open, for `./vizhubctl status` and the home page card |

## How it works

```
browser ── gateway :8892 ── alphagenome/server.py :8897 (THOR)
                                   │  ssh -i state/alphagenome/freya_ed25519   (restricted key)
                                   ├─ remote.sh status | start | stop | stop-force | restart-web
                                   └─ tunnel 127.0.0.1:8898 → FREYA 127.0.0.1:8080 (AlphaGenome's proxy)
                                                               ├─ GPU workers (systemd user units on FREYA)
                                                               └─ AlphaGenome Atlas (basePath /alphagenome)
```

- **Start** runs `remote.sh start` on FREYA, which starts AlphaGenome's `deploy/start.sh` in the background: both
  workers, the proxy and the Atlas. That takes about 1–3 minutes. The page polls until the proxy is ready, opens the
  tunnel and goes to the Atlas.
- **The GPUs' memory**: other programs share the GPUs (on CHAMPAGNE, root's `dicom_flow` containers). Each GPU card
  shows its free memory, AlphaGenome's own share and the other programs holding it, by account, short command and
  memory (`root: dicom_flow.inference.scripts.run, 19.1 GB`). When a GPU leaves AlphaGenome less than
  `VIZHUB_ALPHAGENOME_GPU_MEMORY_GB` (4 GB; about 3.4 GB at the 131 kb peak, 8.5 GB at 524 kb), the page warns
  that predictions on that GPU will fail with "out of memory". **Start stays enabled**: the proxy sends requests to
  both GPUs, and the other GPU keeps working.
- **When something goes wrong**, the page says what:
  - *Out of memory*: if a worker logged CUDA out of memory since it started, the status chip says so (`Ready · GPU 1
    out of memory`), and a notice names the **physical** GPU, when it happened and which programs hold that GPU's
    memory now. The worker's own message counts GPUs from its `CUDA_VISIBLE_DEVICES`, so its "GPU 0" is
    `alphagenome-worker@N`'s physical GPU N; `remote.sh` maps it.
  - *A failed start*: `remote.sh` keeps `deploy/start.sh`'s exit code. The page then shows **Start failed** with the
    reason: AlphaGenome's own host checks (their lines), the start timing out (which service crashed or is restarting,
    with its last error, which services are not active, which GPU lacked memory), or another exit code with the
    log's last lines. The raw start-up log stays below. **Start again** stays possible; **Stop** frees the GPUs if
    services are still running. A stop forgets the failure.
  - *A crashed service* (failed, restarting, or restarted by systemd) is named with its last error line.
  - Only AlphaGenome's own services are ever started or stopped: other programs on the GPUs are only listed.
- **Idle stop**: if it was started from the page and nobody has predicted anything for
  `VIZHUB_ALPHAGENOME_IDLE_MINUTES` (60), it is stopped. Predictions, gene, motif and variant lookups, and a page load
  all count as use. The Atlas's 15-second health and track-list polls don't count, so a forgotten tab does not keep the
  GPUs busy. AlphaGenome started by hand on FREYA (`start_alphagenome.sh`) is never stopped automatically.
- **Who can stop it**: anyone signed in, unless someone else used it in the last 10 minutes. Then only an
  administrator can. `remote.sh stop` refuses while other programs use the model: batch SNP predictions
  (`predict_snps.py`, `run_background_snps.py`, …) or other clients connected to the proxy or workers. Only
  administrators can override that with `stop-force`, after a confirmation.
- The Atlas is served unchanged through the tunnel; the path stays `/alphagenome/…`. Omics Studio's session cookie is
  not passed on, and responses come uncompressed (the Atlas would answer zstd, which not every browser reads).

## ChromBPNet

The Atlas's **CHROMBPNET · ATAC** section (rail, below *Variant effect*) scores the variant with the lab's ChromBPNet
models: up to 8 cell types from the WashU, IGVF13 and CZI groups together, each the mean of its 5 folds, scored as
`~/baldar/app/chrombpnet_varscore` does (log2 fold change ALT / REF of the predicted counts, JSD of the profiles,
active allele quantile among the fold's peaks, IPS, in a peak, the significance rule). Results are in the inspector and,
below the motif track, as tracks per cell type: the predicted ATAC (REF, ALT or ALT − REF, the view's toggle) and the
DeepSHAP counts contribution scores of REF and ALT as base letters (**120 bp** zooms in to read them). It runs on the
AlphaGenome server (FREYA, or CHAMPAGNE for BORDEAUX) with AlphaGenome (`deploy/chrombpnet_worker.py` there, started
and stopped with it), in the lab's refactored ChromBPNet on its JAX engine (environment `chrombpnet-jax`, since
2026-12-28), and counts as use for the idle stop.
The AAQ is estimated from 5,000 peaks per fold until the full peak references are computed in the background
(AlphaGenome's `deploy/README.md` has the details).

## Setting it up

1. `deploy/site.env`: `VIZHUB_ALPHAGENOME_SSH=quanyiz@<FREYA's address>`, then `./vizhubctl configure --yes` and
   `./vizhubctl install`. The port, idle and GPU memory settings are `VIZHUB_ALPHAGENOME_*`; see `deploy/site.env.example`.
2. The key: `state/alphagenome/freya_ed25519` (made with `ssh-keygen -t ed25519`; not in git). On FREYA, add its
   public half to `~/.ssh/authorized_keys` of the account that runs AlphaGenome, restricted to this script and the
   proxy's port:

   ```
   restrict,port-forwarding,permitopen="127.0.0.1:8080",command="/home/quanyiz/.local/lib/omics-studio/remote.sh" ssh-ed25519 AAAA… omics-studio-alphagenome@THOR
   ```

   With `restrict` the key gets no shell, terminal, agent or X11 forwarding. `command=` runs `remote.sh` whatever
   is asked, and `remote.sh` only accepts its five words. `permitopen` limits the tunnel to the proxy's port; use
   `PUBLIC_REST_PORT` of the host's AlphaGenome configuration, which is 18088 on CHAMPAGNE.
3. `./vizhubctl restart alphagenome`; `./vizhubctl status` checks it.

FREYA runs its own copy of `remote.sh`, `~/.local/lib/omics-studio/remote.sh` (mode 700): this checkout is on THOR's disk,
and AlphaGenome's folder can be written by everyone. After changing `alphagenome/remote.sh`, copy it there:
`scp alphagenome/remote.sh quanyiz@<FREYA's address>:.local/lib/omics-studio/remote.sh`. CHAMPAGNE (BORDEAUX's GPU server)
keeps its copy at `~/.omics-studio/remote.sh`.

## Changes made to AlphaGenome for this (2026-11-20)

- `ui/next.config.ts`: `basePath: "/alphagenome"`. The pages' requests go through `apiUrl()` (`ui/app/base-path.ts`).
- `deploy/proxy.py`: the pages' `/ui-api/…` also answers under `/alphagenome/`, and `/` redirects there. The proxy serves
  the built assets (`/alphagenome/_next/` from `ui/dist/client/alphagenome/_next`) itself: vinext 1.0.0-beta.2's server
  does not find them under a basePath in this Cloudflare-plugin build. Command-line
  clients and batch scripts keep using the root (`/v1/…`, `/healthz`). An SSH tunnel's `http://127.0.0.1:18080/` still
  works: it leads to `/alphagenome/`.
- The Atlas uses Genome Canvas's layout (top bar, track rail, stage chrome row, status bar) and Nord theme, light and
  dark, following the same saved choice, in the system font. At the top left, **Omics Studio** (home) and
  **AlphaGenome** (this module's start / stop page) appear only when it is opened through Omics Studio.
  Data colours (tracks, REF / ALT / Δ, motif letters) are unchanged.
- After changing the Atlas, rebuild it in `ui/` (`npm run build`). Then restart its web services on each server that
  runs it: `remote.sh restart-web` (or `deploy/restart.sh` there). The GPU workers keep running.

## Tests

`python3 -B -m unittest discover -s tests` (also in CI) runs the control server against a fake GPU server. The fake
`ssh` covers start, the tunnel, the proxy (path kept, cookie dropped), refusing a busy stop, the key options,
static files and the refused commands of `remote.sh`. `remote.sh status`, `start` and `stop` also run against fake
`systemctl`, `nvidia-smi`, `journalctl`, `ps` and `curl` (the other programs per GPU, out-of-memory lines since the
current start only, a failed start's exit code), and the control server's notices are tested for low memory, out of
memory and failed starts.
