# On-disk layout

Two bind folders hold all durable data. Both stay readable without the
database: the DB is an index, the filesystem is the archive.

```
gam/                      # the project folder (git clone)
├── docker-compose.yml    # the product: app + db + init-permissions +
│                         #   mdns + remote-init + tailscale, pulls the CI image
├── remote/               # payloads baked into the image:
│                         #   gam-tailscale-entry.sh (sidecar) and
│                         #   ensure-permissions.sh (first launch)
├── Dockerfile
├── library/              # BIND-MOUNTED: every uploaded image
│   ├── .deleted/...      # trash (nothing vanishes)
│   ├── _invalid/...      # rebuild quarantine (offender files)
│   └── <tab-name>/
│       └── <subtab-name>/      # folders created when the subtab is
│           ├── finals/<asset-name>.png           # working copy
│           ├── finals/<asset-name>-v1.png        #   ...-vN: replaced uploads
│           ├── originals/<asset-name>.<origext>  # untouched latest upload (a document too)
│           ├── originals/<asset-name>-v1.<origext>  # archived originals of replacements
│           ├── refs/<asset-name>/<nn>-<stem>.png # reference images
│           ├── previews/<asset>-<valueid8>-script.png  # generated, disposable
│           ├── sources/<asset-name>.piskel        # legacy source slot (.pxo / .kra too)
│           ├── sources/<asset-name>-v1.piskel     #   ...-vN: its trail (one N sequence)
│           └── manifest.json                     # FULL subtab mirror
├── output/               # exports (staged, see below)
├── data/postgres/        # DB files; backup = copy this folder
├── data/tailscale/       # sidecar-private state
├── data/runtime/remote/  # status.json, needs-login.txt, gate.txt read by app
├── app/                  # API source + migrations + runner + tests
├── frontend/             # zero-build shell (js/, wiki/)
└── docs/                 # SCHEMA.md
```

## Rules that make the layout dependable

- **Folder names are tab/subtab names. File names are asset names.**
  Typed names are stored lowercase_underscore, so folders and
  files carry that form too. No spaces ever reach the disk layout.
  Renaming anything moves the corresponding path in the same DB
  transaction (advisory lock per name, rollback-move on commit failure).
- **Uploaded filenames never become paths.** References land as
  `<nn>-<upload-stem>.png` (working copies are always PNG), where `nn` is
  the per-asset ordinal and the stem is sanitized. The typed name is what
  appears in `finals/` and at export.
- **Two-copy uploads.** The untouched original archives to `originals/`
  first (fail-abort before the working copy is touched). The processed
  working copy lands in `finals/` and is always PNG. The original may be an
  editor document (`.kra`, `.piskel`, `.pxo`): it is stored as-is and the
  working copy is its flattened render.
- **Replacements are versioned, never destructive.** Re-uploading a
  final (or adopting a preview) renames the slot's current working copy and
  original to `<name>-v1.<ext>`, then `-v2`, and so on beside the canonical
  files.
  The DB, manifests, exports and refs only ever reference the versionless
  name. The `-vN` trail is on-disk history. Renaming the asset moves the
  trail. Deleting the file row trashes it with the slot. The asset row's
  version strip shows it and can restore any version.
- **Legacy source slots still version with their final.** An old
  `sources/<name>.<ext>` row (`assets.source_path`) renames to
  `<name>-vN.<ext>` with the same N as the final pair, so a version stays a
  complete undo. Restoring brings its source back without erasing the
  current one (that one is versioned first). New saves put the document in
  `originals/` instead, as the final's own original.
- **Previews are disposable.** Runner jobs write `previews/`, which are
  regenerated freely. Only "adopt as final" copies one into `finals/`
  (the existing final + original pair is version-archived).
- **Nothing vanishes.** Deleted asset/subtab/tab paths move to
  `library/.deleted/<label>-<timestamp>/`. Names can't start with `.` by
  validation, so trash never collides with a tab.
- Path cap: a derived library path may not exceed 200 characters.

## Tabs create nothing on disk

Creating a tab makes no subtab and no folders.
`library/<tab>/<subtab>/...` appears when the subtab is created. A
cancelled tab creation leaves no empty directory behind.

## `output/` (the export target)

```
output/
├── assets/<tab>/<subtab>/<name>.png    # finals, resized to target when set
├── refs/<tab>/<subtab>/<name>/...      # optional (include_refs)
├── previews/<tab>/<subtab>/<name>/...  # optional (include_previews)
├── text/<tab>/<subtab>/<name>.json     # text bodies + entries + field payloads
├── floorplans/<tab>/<subtab>/<name>.json  # cell maps + movement + spawns (JSON always)
├── floorplans/gam_floorplan.gd        # compat importer copy (one release)
├── codes/<key_type>.json             # gift catalog + verification material
├── godot/gam_animations.gd            # shipped loaders: animations -> SpriteFrames
├── godot/gam_text.gd                  #                -> text records + locators
├── godot/gam_events.gd                #                -> event flow helpers
├── godot/gam_floorplan.gd             #                -> floorplan loader (movement, art)
├── godot/gam_codes.gd                 #                -> code verifier + redeem UI
├── animations.json                     # approved strips + clips registry
├── db-dump.json                        # optional full relational dump
├── manifest.json                       # record of exactly what was written
├── .packages/run-<run_id>.zip          # opt-in per-run snapshots (keep_package)
├── .staging/<stamp>/                   # in-flight export (removed after swap)
└── .archive/<stamp>/                   # replaced / pruned previous versions
```

The pipeline (preflight → staging → diff → atomic swap) is described in
[JSON structures](json-outputs.md). A divergence guard refuses to
overwrite output files that were hand-edited since the last run, and
replaced files move to `.archive/` instead of being deleted.

The Export screen always shows this folder's path and can download the
current package as one zip. With the `keep_package` option, each run also
leaves a zip snapshot in `.packages/`, listed on the same screen for
download or deletion. Everything stays on the same mounted drive.

## The recovery guarantee

Every subtab folder carries a `manifest.json`: a complete mirror of its DB
state (assets with descriptions/done/targets and sort order, file metadata
with sizes and hashes, capability payloads, floorplan maps (dimensions,
types by name, cells, edges, in-cell placements, portals, tagged spawns with
their pools and Event mechanisms) and the definitions of
any custom capability types in use). The mirror is rewritten
**atomically after every committed mutation** by the handler that made the
change, so a successful request always means a fresh mirror.

Mirror rules:

- **No uuids.** Names are the on-disk identity. `synced_at` is the only
  volatile field. This is what lets the rebuild prove itself: wipe the DB,
  rebuild, and the mirrors come back byte-equal. It also covers capability
  payloads: a `file_ref` `{"file_id": uuid}` is rewritten to the stable
  `{"file_path": "<library-relative path>"}`, and an `obj_ref`
  `{"obj_id": uuid}` to `{"obj_path": "Tab[/Sub[/asset]]"}`,
  so the new id is re-derived at rebuild time and no uuid leaks into the
  mirror. Floorplan content follows the same rule: object types and linked
  assets appear as names/name paths, never ids. Portal pairs are
  mirrored by partner name too.
- Custom capability types used inside the subtab are embedded (`types`),
  including the subtab's own entry type. Built-ins are referenced by
  `builtin_key` since migrations reseed them.
- Renames and moves re-sync both endpoints. Deleting a subtab moves its
  mirror into `.deleted/` with the folder.

Recovery tooling (Settings screen, admin API):

| | |
|---|---|
| `GET /api/admin/integrity` | read-only audit: dead links, strays, drift, size/sha, dangling `file_ref` / `obj_ref` targets, plus `manifest_missing` / `manifest_invalid` / `manifest_stale` |
| `POST /api/admin/manifests/sync-all` | re-mirror every subtab (adopts pre-M6 libraries, repairs write gaps) |
| `POST /api/admin/rebuild` | **DB ← disk**: adopt the library as truth (queued `rebuild` job). Recreates tabs/subtabs/assets/files/capabilities + missing custom types from the mirrors, infers folders that have no mirror, quarantines offenders to `library/_invalid/` (never deletes), reports orphan DB rows |

Because text bodies and entries live only in the DB and these mirrors, the
mirror IS the archive for non-image data: losing `data/postgres/` costs a
rebuild, not the library. The `_invalid/` and `.deleted/` folders are
excluded from strays by design.
