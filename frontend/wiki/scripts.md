# Script runners

Capability types can carry executable generators. The type's `runner`
column decides what "run" means. The payload's `script` field holds the
code.

| runner | Engine | Job kind |
|---|---|---|
| `null` | data only (the table shows `output_kind`) | - |
| `godot` | headless Godot 4.7 GDScript | `godot_render` |
| `python` | container Python 3.12 + Pillow | `python_render` |
| `pil` | reserved, unusable (kept for the CHECK) | - |

Eligibility keys on the `runner` column (not the builtin), so any
user-defined type runs on either engine. `output_kind` is `image` for
rendering types.

## The contract (both engines)

Invoked inside the app container:

```
godot:  xvfb-run -a /opt/godot/godot --headless --path /srv/gam/runner \
        --display-driver x11 --rendering-method gl_compatibility \
        --script res://jobs/<job-id>.gd -- --out <abs png> --lib <library root> [--base <abs file>]

python: <container python> <job-file.py> --out <abs png> --lib <library root> [--base <abs file>]

env:    GAM_CTX=<abs path to <job-id>.json>   # the context file, see below
```

- `--out` is an absolute PNG path the script MUST write. The job fails if
  the exit code is non-zero, the file is missing/empty, or it does not
  decode as PNG.
- `--lib` is the library root, fixed inside the container, so scripts can
  read existing art by path (`Image.load_from_file()` in GDScript,
  `PIL.Image.open` in Python). Prefer the context file below over
  hand-built paths.
- `--base` is passed when the payload has a `base_file`
  (`{"file_id": ...}` file_ref pointing at ANY library file) so scripts
  can derive from one specific input.
- Timeout: payload `timeout` (seconds), clamped 5..600, default 120. The
  worker kills overruns (exit -9 logged).
- The script body comes from the payload `script` field, written to
  `runner/jobs/<job-id>.gd|.py` for the run and deleted after (the
  context file with it).

## The context file (GAM_CTX)

The environment variable `GAM_CTX` names a JSON file GAM writes for every
run. It answers "what am I called, where does everything live" so a
script NEVER hardcodes library paths:

```json
{
  "tab": "Icons", "subtab": "Items", "asset": "sword",
  "lib": "/srv/gam/library",
  "out": "/srv/gam/library/Icons/Items/previews/sword-ab12cd34-script.png",
  "final": "/srv/gam/library/Icons/Items/finals/sword.png",
  "base": "/srv/gam/library/Chars/Portraits/finals/hero.png",
  "inputs": {"glow": "/srv/gam/library/VFX/Frames/finals/frame_gold.png"},
  "value_id": "..."
}
```

All paths are absolute. `final`/`base` are `null` when absent. They are
resolved from immutable ids AT RUN TIME, so renames of the referencing
or referenced asset never break the script. Reading it:

```gdscript
var data := JSON.parse_string(FileAccess.get_file_as_string(
    OS.get_environment("GAM_CTX")))
```

```python
ctx = json.load(open(os.environ["GAM_CTX"]))
```

## Targeting inputs

- **`base_file`** (file_ref field, rendered as a searchable picker):
  type a name, pick `tab / subtab / asset · role · file` from ANY tab.
  It arrives as `--base` and as `ctx["base"]`. The value is stored as
  `{"file_id": uuid}`, a file row that survives every rename.
- **Named inputs** (`inputs` group field on the built-in script type, or
  any user type): rows of `{alias, file}` resolved into
  `ctx["inputs"][alias]`. Use this when a script composites several
  library images.

## What happens on success

The PNG registers (or updates) a `preview` file row with provenance
`source_value_id = <cap value id>`. Preview paths are
`<tab>/<sub>/previews/<asset>-<valueid8>-script.png`, one per capability
INSTANCE, so a godot and a python script on the same asset never collide.
Re-running updates the same row. `approved` resets to false. The run
widget prints exactly where the file lives.

![Godot script block with run status and output paths](img/m16-script-run-widget.png)

Two explicit, non-mandatory promotion steps:

- **Adopt as final** (`POST /api/files/{id}/adopt`) copies preview →
  `finals/<name>.png`. The existing final archives to `originals/` first,
  preserving the two-copy rule. This OVERWRITES the working art.
- **Add as image** (`POST /api/files/{id}/add_image`) copies preview → a
  NEW `reference` image in the asset's image list
  (`refs/<asset>/<nn>-<label|script>.png`). Nothing existing is touched.
  Re-adding accumulates numbered slots. Use it when the script derives a
  variant rather than replacing its source.

![Job log from a finished script render](img/m34-job-log.png)

![Jobs screen with the render queue](img/r12-jobs.png)

## Rename and delete safety for references

Payloads keep `file_id`. Library `manifest.json` mirrors keep
`{"file_path": ...}` (uuid-free by design, resolved back at rebuild).
`output/text/*.json` keeps
`{"ref": "<tab>/<sub>/<asset>", "role": "...", "file": "<export path or null>"}`.
Deleting a file leaves a `dangling_ref` finding in Settings → Library
integrity. Repair by editing the payload.

## Failure isolation

A broken script fails alone. Each script is its own job:
`FOR UPDATE SKIP LOCKED` claim, 5-minute stale-claim expiry, heartbeat
while the subprocess runs, attempt counter, cooperative cancel
(`cancel_requested`), full stdout/stderr tail in `jobs.log`. A crashing
script never stops a batch (`POST /api/jobs/render` queues the whole
scope, and the Jobs screen shows per-job status).

## Derivation is the documented default

Scripts should start from existing library art and transform it (tint,
composite, pad, mask, recolor), not draw from scratch. The seeded starter
(migration 017) reads `GAM_CTX`, derives from `ctx["base"]` when set, and
is a minimal working renderer you can edit in place.

## Trust model

User-authored scripts execute as the container process: no sandbox, no
per-user filesystem limits, with reach into `library/`, `output/`, the
database, and the LAN. The login is the boundary, split by
function. Executing scripts is gated per engine behind the
`run.godot` / `run.python` permission keys. Accounts without them
(helpers, agents) cannot execute through any entry point. Grant run keys
only to people who may as well hold a shell on the host. Keep deployments
LAN-only and never publish port 8420 (see [Running & ops](ops.md)).
