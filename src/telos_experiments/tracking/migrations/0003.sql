-- Tracking schema version 3. The column `arms.last_state` leaves.
-- It held the `state` of the result call of the system, `running` or `ended`. Under
-- contracts 0.8.0 there is no result call: the end of the system's work is its `terminal`
-- record, already a row of `terminals`. A column whose source is gone leaves.
-- A finished run exported at version 1 or 2 keeps the column it was written with.
ALTER TABLE arms DROP COLUMN last_state;
