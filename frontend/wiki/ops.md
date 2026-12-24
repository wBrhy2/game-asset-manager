# Running & ops

## Compose stack

`docker-compose.yml` is the product file. Eight services ship in every
`up`, including three one-shot setup services:

| Service | Image | Notes |
|---|---|---|
| `db` | `postgres:16-alpine` | never published, healthcheck `pg_isready`, data in `./data/postgres` |
| `init-permissions` | same CI image | one-shot, runs as root: creates `library/`, `output/` and the runtime folders when missing and gives them to `APP_UID:APP_GID`. The app waits for it and then runs as that user |
| `app` | CI image `ghcr.io/wbrhy2/game-asset-manager:main` | **never builds**, port mapping from the `x-host-port` anchor (long syntax, `8420` by default), `pull_policy: always` like every service sharing the image, runs as `APP_UID:APP_GID` |
| `mdns` | same CI image | **never builds**, `network_mode: host`, no volumes. The announcer sidecar announces `gam-<stack>.local`. Silence it with `GAM_MDNS=off` or by dropping the service |
| `remote-init` | same CI image | one-shot: copies the Tailscale entry script from the image into the `remoteconf` named volume. No host folder to prepare |
| `tailscale` | `tailscale/tailscale:stable` | starts with every `up`, **inert until two consents hold**: hardened passwords and the Settings toggle. The collaborator sidecar joins YOUR tailnet and serves the app over TLS, with no host port, no shipped keys and no host file to create |
| `editor-worker-init` | same CI image | one-shot: copies the headless editor payload from the image into the `editorworkerconf` named volume |
| `editor-worker` | `mcr.microsoft.com/playwright/python` | headless Chromium pages for the editor relay, no published port. Inert until a worker token and acting account are set (see below) |

First launch needs no host setup. `init-permissions` runs the script
baked into the image at `remote/ensure-permissions.sh` before the app
starts, so a pasted compose file works on a fresh folder. The top data
folders get mode `2775` (group-writable, and setgid so new entries
inherit the group). Below them, an ownership repair walk chowns any
entry that does not belong to `APP_UID:APP_GID` back to the app user.
That repairs libraries written by older builds where the app ran as
root and left root-owned files behind. The walk runs on every start and
only touches entries with the wrong owner, so a settled library costs
one directory scan. Set `REPAIR_OWNERSHIP=0` in the environment to skip
the walk on a very large library. The Postgres folder under
`./data/postgres` is never touched. When your host user is not uid
1000, set `APP_UID` and `APP_GID` in the shell or a `.env` file next to
the compose file and both the init service and the app pick them up.

At start-up the app waits for the DB (`GAM_DB_WAIT_S`, default 60),
applies `app/migrations/NNN_*.sql` in order, creates `library/`,
`output/` and the runtime dir, starts the in-process job worker and
serves the UI.

The compose file never builds. Every service on the CI image uses
`pull_policy: always`, so one command starts and updates the stack. A
stale cached image can never run the init service with scripts older
than the compose file. Update flow:

```bash
docker compose up -d
```

Pin a build by setting the service's image tag to CI's short-sha tag
(`:abc1234`). Develop from the working tree with `compose.dev.yml`
(overlay with `build:` + source mounts).

**On the home deployment the stack runs on the NAS (OMV) through the
Compose UI. Only the user updates stacks there.** OMV gotcha: a Compose
service runs from `/srv/compose/<service>/`, so relative bind mounts in
its YAML do not reach the repo's folders. Use absolute paths.

## Environment variables

| Var | Default | Purpose |
|---|---|---|
| `GAM_USER` / `GAM_PASSWORD` | `gam` / `gam` | seeds the FIRST admin account (permissions `*`) when the `users` table is empty. Afterwards accounts live in the database and are managed under Utilities → Users |
| `GAM_LIBRARY_ROOT` | `/srv/gam/library` | library bind folder |
| `GAM_OUTPUT_ROOT` | `/srv/gam/output` | export target |
| `GAM_RUNNER_ROOT` | `app/runner` | minimal Godot runner project |
| `GAM_RUNTIME_DIR` | `./data` | scratch (canary renders, job files) |
| `GODOT_BIN` | `/opt/godot/godot` | headless engine binary |
| `DB_HOST` / `DB_PORT` / `DB_NAME` / `DB_USER` / `DB_PASSWORD` | `db`/`5432`/`gam`/`gam`/`gam-local-db-pass` | Postgres connection |
| `GAM_DB_WAIT_S` | `60` | startup DB wait |
| `GAM_WORKER` | `1` | set `0` to run the API without the job worker (tests) |
| `GAM_MDNS` | `on` | `off` disables the LAN mDNS announcement |
| `GAM_NAME` | compose project | instance label: `GAM-<name>` service + `gam-<name>.local` host. It also pre-populates the banner label (below) |
| `GAM_MDNS_PORT` | `8420` | port advertised (match the app's published mapping) |
| `GAM_MDNS_ROLE` | `sidecar` | `self` = the app announces directly (host-network single-container). With the default the `mdns` sidecar service owns the announcement |
| `GAM_ADVERTISE_ADDR` | auto | override for the advertised IPv4. By default the sidecar uses the host's default-route LAN address |
| `APP_UID` / `APP_GID` | `1000` / `1000` | host user that owns the bind folders. `init-permissions` gives the folders to this user and the app runs as it. Set these when your account is not uid 1000 |
| `REPAIR_OWNERSHIP` | `1` | `0` skips the first-launch ownership repair walk under `library/`, `output/` and the runtime folder |
| `PROJECT_MODE` | `2775` | mode `init-permissions` sets on the top data folders |
| `GAM_EDITOR_WORKER_TOKEN` | empty | shared secret for headless editor worker connections. Set the same value on the app and the worker. Empty disables the token path |
| `GAM_EDITOR_WORKER_USER` | empty | uuid of the account the worker pool acts for. Empty keeps the worker idle |
| `GAM_EDITOR_SESSIONS_MAX` | `4` | total headless editor pages. `0` disables headless editing |
| `GAM_EDITOR_WARM` | `1` | warm editor pages kept ready |
| `GAM_EDITOR_IDLE_REAP` | `120` | seconds before an idle extra editor page closes |
| `GAM_EDITOR_WORKER_MEM` / `GAM_EDITOR_WORKER_CPUS` | `3g` / `2` | compose memory and CPU limits for the worker service |

Sign-in defaults are a convenience for a LAN box. Sign in with the seed,
then give the admin a real username and password: Utilities → Users (the app
keeps a warning banner up while `must_change` is set). After the first
startup, `GAM_USER` / `GAM_PASSWORD` in the environment no longer matter.
The `users` table is the source, and the db-dump export includes it.

## Instance banner name

The strip at the very top carries a centred label: this instance's name
(`GAM-<stack>` from `GAM_NAME`), which doubles as the game/project label
when one stack serves one project. Settings → Instance lets an admin
replace it with any display string (for example the game title). It is
stored server-side, so every account and browser sees the same banner,
including on the sign-in page. Clearing the field and saving goes back to
the instance name. The name does not change the mDNS announcement, which
still follows `GAM_NAME`.

![Topbar with the centred instance banner](img/m01-topbar.png)

![Settings Instance card with the banner name field](img/m27-settings-instance.png)

## Floorplan editor limit

Settings → Floorplans holds the largest width or height a floorplan grid may
have, per dimension (default 250, range 1..1000). It is stored in
`app_settings.floorplan_max_dim` and shipped to the editor through
`/api/meta`. Lowering it never truncates an existing plan: the library
integrity audit reports plans that are now over the setting, and the editor
refuses new content beyond it.

![Settings Floorplans card with the grid size limit](img/m47-floorplan-settings.png)

## Users and permissions

Accounts sign in to the web UI, the API (Basic/Bearer), and `/mcp` with the
same credentials and the same permission checks.

- **Read is free.** Every signed-in account browses everything: tabs, assets,
  capabilities, jobs, integrity, this Manual (the account list itself is
  admin-only, and the completion report asks for `report.view`). A read-only
  helper is an account with no permission boxes ticked.
- **Mutations need keys.** Eighteen permission keys, edited per user on the
  Users card (the same registry the server enforces, `GET /api/perms`).
  Create/edit and delete are separate keys per area (`library`, `files`,
  `caps`, `vocab`), so "write but never delete" is one preset. The runners,
  export (+ its prune), the rebuild tools, the db-dump, and user management
  each gate separately.
- **The admin.** The seeded bootstrap account holds `*` (everything,
  including keys added in future versions). It creates everyone else. The
  last account holding `users.manage` can never be deleted or demoted, so a
  stack cannot lock itself out. Anyone may change their own password
  without extra rights.
- **Agents get accounts.** Point an MCP client's Basic auth at a dedicated
  user: a browsing agent needs zero boxes, a building agent only the keys it
  needs. Denied tools report the missing permission key.
- **Password storage** is salted PBKDF2 in Postgres. Sessions die with a
  password change or rename. The library folder structure never carries
  account identity, so accounts change freely without touching files.

![The Users screen](img/m11-settings-users.png)

## Network posture: LAN only

Capability scripts (godot/python runners) execute arbitrary
signed-in-user code inside the container, deliberately unhardened: no
sandbox. Treat GAM like exposing a Python terminal on this host. The
`run.godot` / `run.python` keys decide who may execute scripts at all,
so keep helpers and agents outside them. Never port-forward 8420. For
remote access use a VPN and treat the tunnel as LAN traffic. The stack also
ships an opt-in Tailscale sidecar that does this. See
[Remote access](#remote-access-the-tailscale-sidecar).

Within that trust zone the stack makes itself findable: an
`mdns` service (same image, host networking) advertises
**`GAM-<stack>._http._tcp` plus `gam-<stack>.local`** named after the
compose stack it was spun up as, so a second stack under another name
gets its own address with zero config. It is on by default
(it only reaches the LAN, the same audience as the port) and can be
silenced with `GAM_MDNS=off` or by dropping that service. The announcer
cannot be the app container itself: bridge-networked multicast never
crosses to the LAN. Settings → Network shows what the instance declared.
`.local` is segment-local: it does not resolve across VLANs or your
VPN. Windows needs Bonjour. For those cases, a LAN DNS record pointing at
the host is deployment config, not a product feature.

![Settings Network card showing the LAN announcement](img/m33-settings-network.png)

## Remote access: the Tailscale sidecar

For named collaborators outside the LAN, the stack carries a sidecar and
a one-shot init service. Both start with every
normal `up`. The sidecar is a resident supervisor: it builds no tunnel
until two consents hold, and it never needs a restart or a host file.

1. **Real passwords.** No account may still carry the `must_change`
   flag. While one does, the app treats the stack as unhardened and
   never writes its enrollment flag. The bootstrap admin starts with
   that flag, so a fresh deploy is gated until its password is changed.
2. **The admin toggle.** Settings -> Network's Remote access card has
   "Allow remote access", default off. Only `users.manage` accounts see
   the card at all. Turning it on asks once, then acts.

Both true means the app writes `data/runtime/remote/allow-enroll`. The
wrapper checks that file every 5 seconds. With either consent missing it
writes `gate.txt` naming the reason and waits, so no `tailscaled` runs
and nothing dials tailscale.com. The moment both hold it starts the
tunnel. Withdrawing either one runs `tailscale logout` and returns to
the wait state within seconds. GAM ships no tunnel of its own and no
credentials: the sidecar joins **your** Tailscale network. Because the
supervisor never exits, no restart command exists anywhere in the UI.

![Settings Remote access card with the consent toggle](img/m33b-settings-remote.png)

**Why the isolated network still works.** The sidecar is the only
member of a dedicated `remote` network. App and db stay on the stack's
default network. Containers that share no network cannot reach each
other: no DNS name, no route, no IP path. Code run
inside the app container (capability scripts) has no way into the
sidecar, no `tailscaled` SOCKS proxy to abuse, and no pivot onto your
tailnet.

The sidecar still has to reach the app, and it does so through the
host, not through a container network. `host.docker.internal` resolves
to the host's own address on the sidecar's bridge. The proxy opens the
published port 8420 there, and the host forwards it into the app
container like any other inbound connection. Network isolation covers
container-to-container traffic. Container-to-host traffic is what
`ports:` publishing is for, so the serve path keeps working.

Two caveats ride on that path. The mapping must stay bound on the host
interface: the shipped mapping from the `x-host-port` anchor qualifies,
a loopback-only bind like `127.0.0.1:8420:8420` would not carry gateway
traffic. The port itself is
set in one place, the `x-host-port` anchor at the top of
`docker-compose.yml`: the mapping, both mDNS announcements and the
sidecar's serve target all read it.

Troubleshooting: the card says "starting" while the sidecar has not
produced a report yet. Check that both `remote-init` and `tailscale`
are present in `docker ps -a`. The init container must exit 0 after
copying the payload from the image into `remoteconf`. The tunnel service
cannot start before it succeeds. No host `remote/` folder is involved
any more, so copying files there never fixes anything. A closed consent
is not a crash: the wrapper waits with `gate.txt` naming the tier and
starts on its own when the missing consent lands.

**Wizard path (browser only):**

1. Make a free tailnet at tailscale.com. MagicDNS + HTTPS (both default
   on) give the node its browser-openable ts.net name.
2. Change any default-password account (banner, or Utilities -> Users).
   This clears the first consent.
3. Settings -> Network: turn on "Allow remote access" and confirm.
   Within a few seconds the card shows a one-time Tailscale login link.
4. Open that link and approve the device. If your tailnet uses device
   approval, an admin confirms the node there too.
5. The card then shows **enrolled** plus the collaborators' address:
   **`https://gam-<stack>.<tailnet>.ts.net`** (TLS certificate issued
   by serve, no host port published, Funnel explicitly turned off by
   the sidecar wrapper).
6. Collaborators install the Tailscale client, sign into the tailnet you
   invited them to, and open that URL. Access control is your tailnet's:
   the default policy allows it. A tighter ACL can restrict tcp/443 on
   this node to specific users or tags. Without MagicDNS, use the node's
   100.x address.
7. To revoke: flip the toggle off. The node logs out and the tunnel stops
   within seconds. To withdraw fully, also log the node out in the
   Tailscale admin console and delete any key you minted.

While a tunnel is live, every signed-in account sees a full-width banner
at the top of the app naming the node. That is deliberate: a claim
nobody started should be impossible to miss.

**Headless path (no browser step):** the same two consents apply. Mint
an auth key in the admin console (reusable, or ephemeral + pre-approved
by tag for throwaway boxes) and add `TS_AUTHKEY=tsauth-...` to the
tailscale service's environment before starting it. The wrapper enrolls
directly and the card skips straight to enrolled. A rejected key appears
on the card as an error with the reason. Enrollment persists under
`./data/tailscale`, so restarts need the key only when that folder is
gone.

The sidecar's own settings, none needed by default:

| Var | Default | Purpose |
|---|---|---|
| `TS_AUTHKEY` | empty | headless path only. The wrapper reads it once, the app never sees it |
| `TS_HOSTNAME` | `gam-<stack>` | tailnet node name, mirrors the mDNS naming |
| `TS_USERSPACE` | `true` | proxy-only networking, no tun device |
| `GAM_SERVE_PORT` | `8420` (compose passes the `x-host-port` anchor) | the app's published host port the serve proxy targets |
| `GAM_REMOTE_REPORT` | `/opt/gam/runtime/remote` | where the wrapper mirrors state (host: `./data/runtime/remote`) |

Only `users.manage` accounts may read `GET /api/remote/status`.
Every signed-in account may read `GET /api/remote/banner`, which reports
only whether a tunnel is live and its node address, never the login URL.
The device login URL lives in one host file (mode 600) and the
admin-only status response: the wrapper scrubs the link from the service
log after parsing it, and tailscaled's own output is discarded.

The tunnel authenticates **reach** and nothing else. What a visitor may do
inside GAM stays the app sign-in's decision: through the tunnel they
meet the same accounts, permission keys, and script runners as a LAN
colleague. Tailnet membership and app accounts are separate gates. Invite
deliberately to both.

## Headless editor workers

An agent can edit an asset even when no person has it open in a page. The
`editor-worker` service runs headless Chromium, and the app asks it to
open a hosted editor page for an asset when the relay needs one:
`editor_edit` with `mode: headless`, or `open_in_editor` when nothing is
connected. Sessions are browser pages in one browser process, never
containers, so GAM needs no Docker socket.

The worker authenticates with `GAM_EDITOR_WORKER_TOKEN`, a shared secret
the app reads too, never an account password. It acts for the account in
`GAM_EDITOR_WORKER_USER`, so tab scopes are checked for that account:
give it access to the tabs it must edit. Both values are empty by default,
and the worker then waits doing nothing. The token grants the reach of
every account it names, so treat it like the database password.

One page stays warm, and up to `GAM_EDITOR_SESSIONS_MAX` run at once. A
page idle longer than `GAM_EDITOR_IDLE_REAP` seconds closes, and the warm
count is restored. The knobs are in the environment table above.
Dropping the two worker services leaves the relay working for pages a
person has open.

## The image

`python:3.12-slim` + FastAPI/psycopg2/Pillow/httpx + the `mcp` SDK (the
built-in `/mcp` endpoint), Godot 4.7 stable
headless in `/opt/godot/` (Xvfb + mesa so SubViewport renders work, and the
build verifies a canary render), ImageMagick + ffmpeg, the runner
project, the frontend shell, and two editor forks built into the image:
Piskel from `piskel/` in a `node:22-slim` stage (static output lands in
`frontend/piskel/`, Node never ships) and Pixelorama from `pixelorama/` in
a Godot stage (the web export lands in `frontend/pixelorama/`, the build
toolchain never ships). `app/`, `frontend/`, `remote/` and
`editor-worker/` are COPYed in. The GAM frontend itself has no build
step. The CI image does not carry `scripts/`.

## GitLab CI

`.gitlab-ci.yml` builds the image, verifies it inside (validation suite +
Godot canary baked into the build), and pushes
`:main` + `:<short-sha>` to the registry. The runner is the docker
executor registered on the NAS. Gotchas verified: GitLab ≥15 rejects
multi-line `script:` scalars, and YAML plain scalars containing `': '`
silently become mappings. Keep script entries single-line quoted
strings. The same job also pushes both tags to
`ghcr.io/wbrhy2/game-asset-manager` when the masked `GHCR_TOKEN` variable
is set (a GitHub token with the `write:packages` scope). The Dockerfile
carries the OCI source label, so GitHub links the package to the public
repository. Until the variable exists, the job prints a skip line and
stays green.

Pulling the image needs a token on each host that runs compose:

1. GitHub → Settings → Developer settings → Personal access tokens, with
   scope `read:packages`.
2. One-time login on the host:

```bash
docker login ghcr.io -u <your-github-username> -p <token>
```

The daemon stores the credentials, so later `docker compose up -d` / `pull`
need no setup. Making the package public allows anonymous pulls instead,
which this network posture does not recommend.

### Publishing a release to GitHub

Development happens on GitLab. GitHub carries releases only. The public
mirror is `git@github.com:wBrhy2/game-asset-manager.git`, updated by the
manual `mirror-to-github` job in the `release` stage:

1. Bump `__version__` in repo-root `__version__.py` and commit it.
2. Tag that exact commit and push the tag:
   `git tag v0.1.0 && git push origin v0.1.0`.
3. Wait for the tag pipeline's build to pass, then click play on
   `mirror-to-github` when you want that tag public.

The job is optional (`allow_failure: true`). The tag pipeline turns green
as soon as the build passes. The publish button then waits for a click.
An intermediate tag stays green and unpublished as long as you do not click.
Clicking is the only thing that writes to GitHub.

The job refuses to push unless the tag looks like `vX.Y.Z`, equals `v` plus
`__version__` from repo-root `__version__.py`, and sits on the tip of `main`.
It creates a generated source-only commit as GitHub `main` and pushes that
commit plus the release tag. Keep app source, frontend, godot-addon, remote,
skill, shipped packaging, README, LICENSE, compose, requirements, version
and Docker config.
README images reuse `frontend/wiki/img`. Exclude screenshots, app tests,
scripts, docs, agent instructions, planning, notes, `compose.dev.yml`, runtime
data, caches and generated files. Future releases append without force pushes.
A divergence fails instead of rewriting public history. Replacing an existing
full GitHub history needs a one-time explicit
`scripts/publish_public_release.py --replace-history` operation, a backup,
approval, and re-clones.
The deploy key lives in the protected, masked `GITHUB_DEPLOY_KEY_B64`
variable. `v*` tags are protected, which is what exposes that variable to
the job and nothing else.

The compose file pulls its published image. Cloning GitHub does not clone
runtime data, tests, planning, or development history.

## Support

The tool is provided for free. If you use it on a revenue generating
project, a courtesy contribution of $50 after you have thoroughly tested
the tool is appreciated: <https://ko-fi.com/beacondark>

## License

Source-available under the repo's `LICENSE` (Beacon Dark Source-Available
License 1.0): free to use, modify, host, and redistribute, including free
services for other people. Selling the software or charging for access to it
needs a written commercial license from
[wBrhy2](https://github.com/wBrhy2). Games and exported
content made with it carry no restriction. Third-party pieces keep their own
licenses (`marked.min.js` MIT, Godot MIT, the Python requirements).

## Tests

The full pytest suite runs inside the container against the live DB:

```bash
docker compose exec app pytest app/tests -q
```

The no-DB subset (validation rules) also runs from any Python with the
requirements installed:

```bash
python -m pytest app/tests -q
```

Live smokes (copy `scripts/` into the running app first):

```bash
docker compose cp scripts app:/srv/gam/scripts
docker compose exec app python scripts/e2e_m1.py       # CRUD + validation
docker compose exec app python scripts/e2e_m2.py       # uploads
docker compose exec app python scripts/e2e_m3_m4.py    # capabilities + jobs
docker compose exec app python scripts/e2e_m5.py       # export pipeline
```

Playwright browser smokes run **from a workstation** against the live
URL (`GAM_E2E_BASE`, default `http://10.0.0.20:8420`):
`scripts/e2e_ui_browser.py` (login → assets → row expand → Manual screen
→ contrast sweep → zero page errors) and `scripts/e2e_ui_templates.py`
(templates, quick-add, event UI).

`scripts/e2e_m6.py` covers the manifests + rebuild + MCP loop.

`scripts/live_db_loss_demo.py` (`create`, wipe `data/postgres`,
`verify`, `rebuild`) demonstrates the library survives DB loss intact and
the catalog restores from the mirrors.

### Screenshots

The pictures in this manual and the README come from a fixed demo
dataset. `scripts/seed_screenshot_demo.py` builds it (Ships, Characters,
Lore and Events tabs with generic content over sample art) and
`scripts/capture_screenshots.py` shoots every screen and dialog with
Playwright. Canonical files live in repo-root `screenshots/` and are
copied to `frontend/wiki/img/` for the served manual. The wiki guard
test fails if a page embeds an image that is missing or differs from
its `screenshots/` twin, so re-shoot after UI changes rather than
editing pictures by hand.

## Values registry

The topbar Values screen manages the game-side value registry
(`vocab_entries`): every namespace, its registered values, usage counts,
and which types or templates declare it. `game_var` values carry a type
select there: `int` / `string` / `bool`. The type is chosen at mint and
editable afterwards only while the variable is unused. An in-use var's
select is disabled with an explanation, because the server 409s
`PUT /api/vocab/{id}/type` while stored amounts could contradict the new
kind. The screen asks for the manageable view (`?manageable=1`). The
built-in option rows of the structural namespaces (`event_segment_kind`,
`play_direction`, `text_format`) are hidden, and their cards only appear
once you mint custom values into them. The plain API listing stays
complete. Built-in values are never
deletable, and a value still referenced by payloads cannot be deleted
(409 with the occurrence count, so rename it instead). Renaming cascades
server-side through every referencing payload and re-writes the touched
`library/` mirrors like any other committed mutation
([Core concepts](concepts.md)). Each card header also shows an editable
description (what the namespace is for and what points at it), and every
value row an optional note, both free text ≤200 chars. Notes
double as dropdown tooltips in the forms. A non-empty description keeps a
value-less namespace listed, which is how the inline "+ new namespace"
form (name + first value + optional description) creates one.

## Backup & recovery

- Backup = copy `data/` (postgres files) plus `library/` (plain files).
  With M6, `library/` alone is enough to recover: every subtab carries a
  `manifest.json` mirror of its full DB state (assets, file metadata,
  capability payloads, custom type definitions).
- Losing the DB: `POST /api/admin/rebuild` (Settings → Rebuild from
  library, `confirm: "REBUILD"`) adopts the library as truth. It upserts
  tabs/subtabs/assets/files/capabilities from the mirrors, infers folders
  that predate mirrors, quarantines offenders to `library/_invalid/`, and
  reports DB subtabs with no folder (purged only with `purge_orphans`).
  It runs as a job. The structured report lands in the job result.
- Settings → Library integrity (`GET /api/admin/integrity`) audits both
  directions without writing: DB rows → disk (dead links, path drift,
  size/sha with `?deep=1`) and disk → DB (strays, plus
  `manifest_missing`/`manifest_invalid`/`manifest_stale`). It also flags
  payloads whose `file_ref` points at a deleted file (`dangling_ref`) or
  whose `obj_ref` names a deleted object (`dangling_obj_ref`), spawn
  mechanisms included.
  The `-vN` siblings a replacement upload leaves behind are
  listed as `archives` history, never as drift. Fix mirror gaps with
  `POST /api/admin/manifests/sync-all` before rebuilding.

![Settings Library integrity card](img/m30-settings-integrity.png)

![Settings Rebuild from library card](img/m31-settings-rebuild.png)

![Settings Delete tabs card](img/m32-settings-delete.png)
- Migration files already applied are frozen: editing one makes the
  startup checksum guard abort the app. Add the next number instead.
