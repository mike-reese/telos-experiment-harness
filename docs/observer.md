# The observer

The observer is one local web page for one person, with three areas: the ledger of experiments,
the inventory of repositories and versions, and the launch of a new experiment. It holds no
state of its own: the ledger comes from `experiments/` joined with the tracking store, the
inventory from the store and the registered checkouts, the form from the catalogs of two version
rows, the run view from the rows of the store. It runs no Docker, keeps no process handle, and
knows no form name and no measurement name.

## The command and the file

`uv run --extra observer telos-experiment observe [--port 8765] [--config <file>]` serves on
`127.0.0.1` and prints the URL. The package is `src/telos_observer`. It imports
`telos_experiments` (the manifest code, the store, the two ports, the checkout reader), never
the reverse. Python only: `wsgiref`, Jinja2 with plain JavaScript, one CSS file, no network.

`observer.yaml`, the default `--config`, at the repository root, in git, has three required keys, each
path relative to the file: `harness_command`, the prefix (`[uv, run, telos-experiment]`) the
observer appends `experiment <manifest> ...` or `build ...` to; `output_root`; `tracking_db`.
The optional `environment_control_defaults` mapping selects values on the experiment form
when the chosen environment catalog offers them. It does not change the catalog's first values,
which the credential-free conformance episode uses. An unavailable configured default is shown
as a form problem.
The optional `totals` mapping names, as `writer.measurement`, the measurements the totals card
reads: `build_tokens` and `review_tokens` (summed over the stages) and `final_lines` and
`final_complexity` (read at the final stage). Each takes a list; the first name a stage
recorded counts. A name whose writer is neither `system` nor `environment` stops the observer
at start. The code names no measurement.
It names no login: the form shows "Logins on this computer" from the harness's table in
`logins.py`, or "none", and blocks nothing; the run view shows the names handed.

## The catalogs

A catalog is the JSON of a version row, written by the build process from the image it built
and judged. The form reads the catalogs of the two passed rows the address names; the run view
finds a container's catalog by its image id. An image no version row holds (a run from before
the inventory) has no catalog: its measurements draw with no role.

## The pages

- `/` — the ledger: one row for each directory in `experiments/` whose `manifest.yaml` has
  `kind: experiment`, in name order; the name is only a name. Columns: ID, title, tags, parent
  question, the variable (the slot and its forms, `configuration` with the count of slots
  that differ, or `none`, and the repeat count when the manifest repeats), the runs, the
  scores of the arms of the latest run, its verdict (the series verdict of the latest run's
  identity group when the manifest repeats, else the run's), the difference, the status.
  `?tag=<tag>` and `?group=<group ID>` filter.
  `Archive` moves the
  manifest and the artifact roots to `archive/`; the rows stay in the store.
- `/inventory` — the repositories of each kind with their versions, newest first: the id, the
  commit and its subject from the checkout, passed or failed with the first failed check, built
  at, and the checks, the log, and the conformance run inline. The unacted `build` rows are
  "building"; the page reads the store again each 2 s while one exists. Two forms: register (a
  kind, a name, a checkout path; `Browse` lists directories with `?browse=<path>` and offers
  "Register this checkout" on a git repository) writes one repository row through
  `inventory.register`; build (a name, a ref, an optional counterpart `name:ref`) writes one
  `build` row through `control.build` and starts `telos-experiment build --control <id>`. A
  refused register re-renders the page with the message; a refused build is a 409 page.
- `/new` — the launch flow: seven pages, one GET each, the choices in the address, no state
  in the server. Page 1 selects the system repository (the registered list, or the register
  form with `Browse`; registering chooses); page 2 selects the commit (`?system=<name>`: the
  refs and the last 50 commits of the checkout, newest first, each marked by its latest
  version, or any ref typed, resolved to its hash); page 3 is the version of the pair
  (`&system_commit=<hash>`) when its latest row is not passed: `none` shows "no image" and a
  Build button, `building` an unacted `build` row and the 2 s timer, `failed` the checks, the
  log, the conformance run, and Build again; a passed pair skips it. Pages 4 to 6 are the same
  for the environment. Page 7 is the form over the two versions: a group choice (none,
  existing, or new), the card,
  the arms by name (one editor each: the sections and "controls of the system", per arm and
  equal in every arm; the first is the control; Add arm and Copy from control; a hidden `arms`
  field carries the names), ordered stages (one builder prompt and optional build task
  requirements shared by every arm and supplied to builder and reviewer; each builder prompt
  can be filled from a Markdown draft in `experiments/drafts/<set>/prompts/*.md`, and
  requirements from `experiments/drafts/<set>/task_requirements/*.md`; a set is a plain
  directory, not an experiment, and each draft is labelled `<set> / <file stem>`; both remain
  editable), an
  optional initial workspace directory copied
  into the definition, an optional reviewer mode for each stage (the experiment default
  otherwise), the environment (variant, one seed, difficulty, and "controls of
  the environment": one radio group per control its catalog declares, chosen once and
  independent of the system's; "this environment declares no control" when none), the grade
  limit, the start state, the limits, the variable (`slot`,
  `configuration`, or `none`) and the repeats, and the decision rule (the metric is
  `score`). Check builds the manifest, parses it with the harness's parser, and shows its
  problems or the variable in words; it writes nothing. Submit writes `experiments/<next
  free ID>/manifest.yaml` with the two pairs, writes a `start` row through `control.py`, starts
  the harness command on that row, then opens the experiment page. Each page shows the choices
  so far, each a link back.
- `/new/from/<experiment_id>/<run_id>` — starts that same flow with the completed run's
  exported manifest. The form fills every editable setting from the selected run, including
  its ordered stages and arms. If the run had an initial workspace, the new definition copies
  the workspace saved in the run's artifact root. The source run stays in the flow address;
  opening the form and using Check write nothing. A missing export or a setting that the
  selected catalogs cannot express is shown as a problem. The form shows when the selected
  version rows differ from the rows the source run used. The runner still resolves the latest
  passed version for each repository and commit, and logins come from this computer at start.
- `/experiments/<id>` — the card; once the selected run has ended, a totals card with one
  column per arm: total, build, and review tokens; total time (each stage's arm row, start to
  finish) and build and review time (the `system` and `grade` phases of `harness_log`); the
  score of each stage and their mean; and lines and mean complexity at the final stage. A sum
  that lacks a stage says how many stages it covers; a mean covers only scored stages and says
  so; a final-stage number no stage recorded reads "not measured", never zero. Then a stage selector (`?stage=`, default 1), the selected
  stage's prompt and verdict; the series card (every run of the experiment under the selected
  run's identity: each arm's `n`, mean, min, max, and scores, the difference of means, and the
  series verdict, `incomplete` until each arm has `repeats` scores); the arms table (one
  column per arm: the variable, score, status), a score summary and an environment/system measures summary for the selected arm
  (`?arm=`; the control at first), followed by the full telemetry view. The measures summary
  includes every catalog declaration and any extra recorded measure, with its latest value
  or "Not reported". The detailed view still shows each recorded value.
  "Starting" is an unacted `start` row; a
  refused start shows the row's message. While a run row says `running` the page reads the
  store again each 2 s and shows one stop button per arm and `Stop experiment`:
  `POST /experiments/<id>/stop`
  with `scope` writes one `stop` row through `control.py`.
- `/runs/<id>/<run_id>/<arm>?stage=<number>` — one stage execution as its own page:
  the two durations (the
  system's work, the grade) from the harness log; each writer's last terminal next to the
  identity (the pairs, the model, the environment's controls as `key: value` or "none", the
  seed); each measurement its catalog declares, drawn by role (`progress` with a total as a
  strip of steps; else a table of value by `seq`); the record stream, filtered by `?event=`;
  the container rows; the harness log; a conformance run at `/runs/<version id>/<run id>/conformance`.
  The live arm view also lists the current workspace tree with modification times, the first
  2,000 entries. It reads the arm's `workspace/` in the run's artifact root; it adds no
  tracking row and changes nothing in the run. When the arm's environment version or system
  version declares views, the page has an interface section, below.

## The interface section

A system or an environment may declare views in its catalog: pages its image ships that draw
the records of its own container. The build keeps each one with the version, at
`runs/conformance/<version id>/views/<name>.html`. The run page of an arm shows them in an
interface section when either of the arm's versions declares any: the environment version's
views first, then the system version's, each in its catalog's order. Each writer's version is
the one whose image the arm's container row of that writer names, found through
`inventory.by_image_id`, as the catalog of the run view is; a writer with no container yet, and
a version built before views, add no view.

- **Where.** The section sits above the run view, with the page's title and lead, outside
  `<main id="content">`, the region the 2-s refresh swaps. The swap never recreates the frames.
  When the fetched page's section differs from the one shown (an arm's views appear once its
  containers start), the page reloads once.
- **The frames.** One `<iframe sandbox="allow-scripts">` per view, titled with the catalog's
  title, its caption naming the writer. The frame has no origin of its own and loads only its
  document.
- **The view route.** `GET /runs/<id>/<run_id>/<arm>/views/<writer>/<name>?stage=<number>`,
  where `<writer>` is `environment` or `system`, serves the stored file of that writer's
  version with `Content-Security-Policy: default-src 'none'; script-src 'unsafe-inline';
  style-src 'unsafe-inline'; img-src data:`. Another writer, a name the catalog does not
  declare, or a version with no file, is a 404.
- **The lines route.** `GET /runs/<id>/<run_id>/<arm>/lines/<writer>?stage=<number>` is one
  Server-Sent Events stream of that writer's lines, read from
  `stages/<NNN>/arms/<arm>/telemetry/<writer>/records.jsonl` from its first line: one event per
  whole line, its `id` the line number and its `data` the line as the container wrote it. The
  file, not the store, is the source: it is the evidence, and a line is in it before the
  store's insert. The route sleeps in one kernel wait (`Wake`) on the telemetry directory (or,
  while it does not exist, the nearest directory above it) and on the artifact root, so a new
  line wakes it at once. It sends a comment every 15 s while it waits, so a closed tab ends its
  thread, and `event: end` once `run.export.json` exists and the file is drained. A reconnect
  with `Last-Event-ID` resumes after that line. The response has no `Content-Length`.
  The page opens one stream for each writer that has a view.
- **The messages.** A view gets two kinds of message from the page and nothing else:
  `{"kind": "reset"}`, and `{"kind": "lines", "lines": [...]}` with lines of its own writer in
  the order the container wrote them. No view gets the other writer's lines. A frame that loads
  gets `reset` and its writer's lines up to the bar's moment.
- **The replay bar.** The page keeps every line of each writer, in one array for each writer.
  One clock spans both: the slider runs over time, from the earliest envelope `time` of either
  writer to the newest; a position is a moment, and each frame gets its own writer's lines
  whose `time` is at or before it. A line with no readable `time` takes the time of the line
  before it in its own writer's stream. Play moves the moment at 1×, 10×, or 60× of the lines'
  own time; at the newest line it follows the streams while the run lasts and stops at the end
  of a finished one, when every stream has ended. Live follows new lines as they come. A move
  of the slider sends `reset` and then the lines up to the new moment. The bar counts the
  lines each writer's frames hold. The page reads nothing of a line but its `time`.

## Decisions the agent made

1. `wsgiref`, one thread per request; Jinja2 the one dependency; `observe` is an entry point
   of the group `telos_experiment.commands`. The observer keeps no process handle: a start
   and a build are each a row it writes and a command it spawns with `--control <id>`.
2. `Archive` refuses an experiment with a run in progress; a stop goes to it.
3. The form prefills the standard forms, the param examples, the first value of each control
   of both catalogs, the first variant, seed 1, `empty`, and the joint test limits; the
   thresholds and the grade limit are empty. The manifest's `model` is the id alone, the
   control `model_id` of the first arm; the contract asks for no endpoint since 0.15.0.
4. The selection of an arm, a record filter, a browse path, and the choices of the flow are in
   the URL, so a test can check them and a reload keeps them. Numbers show four decimals.
5. The keys `slots` and `slot` of the contract and of the summary are constants in `records.py`.
