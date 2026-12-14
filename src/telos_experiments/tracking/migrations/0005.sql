-- Tracking schema version 5. The logins handed to a container.
--
-- `containers.logins` is the JSON list of the names of the login files the harness copied
-- into the container before its start, `["codex", "claude"]` or `[]`: the names, never the
-- content. The harness copies the same logins into both containers of an arm and none in a
-- conformance episode. Rows from before read as no login handed; their `run.export.json` in
-- git is their record. The column `codex_home_path` leaves: the harness no longer takes a
-- login directory from the manifest, and a column whose source is gone leaves.
ALTER TABLE containers ADD COLUMN logins TEXT NOT NULL DEFAULT '[]';
ALTER TABLE containers DROP COLUMN codex_home_path;
