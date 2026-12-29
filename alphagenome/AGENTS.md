# AlphaGenome in Omics Studio — guide for agents and new sessions

User documentation: [README.md](README.md). The repository rules in [../AGENTS.md](../AGENTS.md) apply.

- `server.py` (standard library, 127.0.0.1:8897, `vizhub-alphagenome.service`): control page and API, the SSH tunnel to
  AlphaGenome's proxy on the GPU server (FREYA), the proxy of `/alphagenome/…` through it, idle stop. `remote.sh`: the
  only thing the restricted key may run on the GPU server (status / start / stop / stop-force / restart-web).
  `web/`: the control page (Genome Canvas's tokens).
- AlphaGenome itself is `~/baldar/alphagenome`, the lab's own project (not a git repository; its guide is
  `deploy/README.md`). Changes there for Omics Studio: basePath `/alphagenome` (`ui/next.config.ts`, `ui/app/base-path.ts`,
  `UI_BASE_PATH` in `deploy/proxy.py`), Genome Canvas's layout and Nord theme, the Omics Studio / AlphaGenome buttons (`ui/app/StudioLink.tsx`). Keep the three base-path places in step (the proxy also serves `/alphagenome/_next/` itself: vinext's server
  misses assets under basePath in this build).
  Never rebuild its `ui/dist` without restarting its web services afterwards (`remote.sh restart-web`): a running Atlas
  serves its assets from that folder. CHAMPAGNE shares the folder.
- **ChromBPNet** (2026-12-04): `deploy/chrombpnet_worker.py` in AlphaGenome's folder (unit `alphagenome-chrombpnet`,
  the lab's refactored ChromBPNet on its JAX engine in `~/miniconda3/envs/chrombpnet-jax` since 2026-12-28, the user's
  decision, on FREYA and CHAMPAGNE alike: the folder is shared; the TensorFlow copies are in AlphaGenome's
  `deploy/backup-2026-12-28-tensorflow/`; CHAMPAGNE's `hosts/cvmed-champagne.env` keeps it on GPU 0 with a 4 GB cap
  and no background references, GPU 1 being root's dicom_flow's),
  started and stopped with the Atlas; `remote.sh` counts it among AlphaGenome's own services (its polls of the proxy
  are not a user). Its background peak references pause while AlphaGenome's worker on that GPU is busy, and wait
  while a batch run holds a cell lock: the user had all full references computed by two transient units on FREYA,
  `chrombpnet-references-0` / `-1` (one per GPU, started 2026-12-04 with AlphaGenome stopped, about 29 hours; see
  AlphaGenome's `deploy/README.md`).
  The user allowed logging in to FREYA from THOR with the account's own SSH key to set it up and test it.
- **The GPUs belong to people's work**: never stop AlphaGenome while batch jobs or other programs use it (that is what
  `stop` refuses; `stop-force` is for administrators on the page), and never stop it if it was started by hand on the
  server. Only a page start is stopped automatically.
- **Other programs on the GPUs** (2026-12-28: root's `dicom_flow` containers on CHAMPAGNE): `remote.sh status` lists
  them per GPU (`nvidia-smi --query-compute-apps`, account and command from `ps`, AlphaGenome's own cgroup PIDs left
  out), the workers' CUDA out-of-memory lines since their current start (`journalctl --user`), and the page start's
  exit code. The page warns below `VIZHUB_ALPHAGENOME_GPU_MEMORY_GB` but **Start stays enabled**, and a failed start is
  explained, not refused (the user's word: "keep it startable; when the start fails, give the reason"). Never stop or
  signal programs that are not AlphaGenome's own.
- **The key**: `state/alphagenome/freya_ed25519` (not in git, 600). The server uses it with `IdentitiesOnly`, never an
  agent or the account's own keys (THOR has no login key for the lab servers since 2026-11-17, by the user's choice).
  It is restricted in FREYA's `authorized_keys` (`restrict,port-forwarding,permitopen,command=remote.sh`). Never widen it,
  and never add another key there for this. The GPU server's address lives only in `deploy/site.env`
  (`VIZHUB_ALPHAGENOME_SSH`), not in git.
- The session cookie never goes to AlphaGenome (`proxy()` drops Cookie / Authorization). AlphaGenome's own admin token
  for global BigWig tracks stays AlphaGenome's.
- Test without FREYA: `tests/test_alphagenome.py` (a fake `ssh` on PATH), or run a second instance with `--remote ""`
  on another port. Never create sign-in sessions on the live store for testing.
