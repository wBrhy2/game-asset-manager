# GAM editor worker

Headless Chromium pages for the GAM editor relay. This is the worker side
of `docs/plans/editor-mcp-plan.md` ("Worker pool: one warm, three on
demand"). GAM stays the portal: the worker is a client that opens editor
pages and lets the relay talk to them.

## What runs where

```
GAM app ---- /ws/editor ---- worker controller (this process)
                                  |
                                  +-- Chromium page: piskel-edit.html?asset=..&worker=1
                                  +-- Chromium page: ... (up to GAM_EDITOR_SESSIONS_MAX)
```

- The process connects to GAM as a worker POOL CONTROLLER: `role: worker`,
  an empty `asset`, and the editor names it can host in `ops`.
- GAM sends `{"t":"open","asset":"<uuid>","editor":"piskel"}` when an op
  needs a worker page for an asset that has none.
- The process loads the matching hosted page with `?worker=1` in Chromium.
  That page connects to `/ws/editor` itself and registers as a worker
  session for the asset. From there the relay sends op batches to the page.
- One page is kept warm on `blank.html`. Up to
  `GAM_EDITOR_SESSIONS_MAX` pages run at once. A page idle longer than
  `GAM_EDITOR_IDLE_REAP` seconds is closed, and the warm count is restored.
- Sessions are browser pages in one browser process, never containers.
  GAM has no Docker socket and the worker does not need one.

## The page contract

The hosted wrapper pages (`frontend/*-edit.html`) do the page half. A page
opened with `?worker=1` must:

1. Read the cookies `gam_worker_token` and `gam_worker_user`. The worker
   sets both on the GAM origin before navigating.
2. Connect to `ws(s)://<host>/ws/editor?token=<gam_worker_token>` and send
   `{"t":"hello","editor":...,"asset":...,"ops":[...],"role":"worker",
   "user_id":"<gam_worker_user>"}`.
3. Answer `op`, `ping` and `open` frames like any other relay page.

The token connection is worker-only. GAM checks tab access for the
named user, never for the worker process. See the Editor relay section of
the Manual's MCP protocol page.

The worker sets no GAM session cookie, so a worker page gets the relay
but not the REST API. The hosted wrapper pages read the API at boot, so
their worker mode must either serve the editor without those reads or
obtain a session another way. That page half is not in this folder.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `GAM_URL` | `http://app:8420` | GAM base URL |
| `GAM_EDITOR_WORKER_TOKEN` | empty | shared secret, must equal the app's `GAM_EDITOR_WORKER_TOKEN`. Empty keeps the worker idle |
| `GAM_EDITOR_WORKER_USER` | empty | uuid of the account the pool acts for. Empty keeps the worker idle |
| `GAM_EDITOR_SESSIONS_MAX` | `4` | total pages. `0` disables headless editing |
| `GAM_EDITOR_WARM` | `1` | warm pages kept ready |
| `GAM_EDITOR_IDLE_REAP` | `120` | seconds before an idle extra page closes |

The two compose limits `GAM_EDITOR_WORKER_MEM` (`3g`) and
`GAM_EDITOR_WORKER_CPUS` (`2`) are read by `docker-compose.yml`, not by
this script.

Set the token on both sides (`GAM_EDITOR_WORKER_TOKEN` in the app service
and in the worker service). A token connection must come from the worker
network path only: anyone holding the token can register a worker session
for any user id. Treat it like the database password.

## Dependencies

- Python 3.10+ (stdlib only for the control socket, `wsclient.py`).
- Playwright for Python with Chromium (`pip install playwright`,
  `playwright install chromium`). The compose service uses
  `mcr.microsoft.com/playwright/python:v1.49.1-noble`, which ships both.

## Running it by hand

```bash
pip install playwright && playwright install chromium
GAM_URL=http://127.0.0.1:8420 \
GAM_EDITOR_WORKER_TOKEN=<token> \
GAM_EDITOR_WORKER_USER=<user uuid> \
python editor-worker/worker.py
```

The pool boots lazily: no browser starts until the first open frame, so an
idle worker costs one idle Python process.

## Shipping

`docker-compose.yml` reuses the CI GAM image for the payload, the same
pattern as the Tailscale sidecar: the `editor-worker-init` one-shot copies
`editor-worker/` from the image into the `editorworkerconf` named volume,
so a pasted compose file has no repo checkout to mount. The
`editor-worker` service runs the Playwright image with that volume
read-only, `mem_limit` and `cpus` from the two compose variables above,
and a 1 GB `/dev/shm` (Chromium's shared memory).
