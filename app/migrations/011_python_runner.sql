-- 011_python_runner.sql — 'python' becomes a real render runner (PLAN §16).
-- Same script contract as godot (--out/--lib/--base), executed with the
-- container's own python3 (Pillow already present). No job handler existed
-- for 'pil'; it stays reserved-dead, the UI offers only none|godot|python.

ALTER TABLE capability_types DROP CONSTRAINT capability_types_runner_check;
ALTER TABLE capability_types ADD CONSTRAINT capability_types_runner_check
    CHECK (runner IN ('godot','pil','python'));

ALTER TABLE jobs DROP CONSTRAINT jobs_kind_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_kind_check
    CHECK (kind IN ('godot_render','python_render','pil_process','export',
                    'rebuild','bulk_reset','import'));
