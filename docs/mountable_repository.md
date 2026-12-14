# The standard of a mountable repository

This page is the standard. A system repository or a test environment that meets it can be
registered, built, tested, and launched by this harness with no person in the path. A new
repository is built to this page from its first commit. The harness enforces each item at the
time named; nothing here is a convention.

This page holds only what the harness enforces at register, build, and launch time. A mounted
repository names nothing outside itself except the contracts package (`telos-contracts`).

## The line

The harness owns the **process** of a build: pick a commit, take its tree, build, tag by the
commit, read the catalog, run one conformance episode, judge the evidence, write the record.
None of that depends on what the system is. The repository owns the **recipe**: what goes inside the image. The recipe is one
declaration the harness reads and never interprets, the same kind of thing as the catalog.

A repository never builds its own image, never names its tag, never writes a label, and never
knows the harness. The harness never reads a Dockerfile for meaning and never holds a recipe.

## The five items

### 1. One Dockerfile at the root of the tree

The file `Dockerfile` is at the root of the repository's tree. It builds with
`docker build <tree>` and no build argument. It declares what the image needs to run: the base
image, the runtime, a browser, the agent tool, the entrypoint.

Enforced at register. A tree with no `Dockerfile` at its root is refused before any build,
with one message that names this item. A build that fails is a version row that did not pass;
the log is in the row.

### 2. The contracts come from the named context `contracts`, the codex from `codex`

The harness hands two build inputs that are not the tree, both named build contexts. The
first, `contracts`, holds the contracts package at the version the harness itself runs. The
Dockerfile installs from it and from nowhere else:

```dockerfile
COPY --from=contracts . /tmp/contracts
RUN pip install /tmp/contracts
```

No `file://` source, no wheel copied in, no build script, no `ARG`, no `LABEL`. The harness
takes the context from its own installed `telos_contracts` package, so the image speaks the
contracts version the harness runs and no other. There is no setting for it.

The second, `codex`, is the install directory of the `codex` on the harness host's PATH,
resolved through its links: the directory that holds `bin/codex`, `codex-package.json`,
`codex-path`, and `codex-resources`, as mise and the npm package lay it out. A system
Dockerfile copies it whole and puts its binary on the PATH; it installs no codex of its own:

```dockerfile
COPY --from=codex . /opt/codex
RUN ln -s /opt/codex/bin/codex /usr/local/bin/codex
```

So the image runs the codex the host runs, and pins no version; an image built on a host
whose codex moved on carries the new one. Decided 2026-09-29, when a system image built with
`npm install -g @openai/codex` froze at 0.158.0 in the Docker layer cache while the host ran
0.159.0, and the backend offers `gpt-6.1-sol` only to the newer client. An environment ignores
the context. When the host has no codex, or one of an unknown layout, the harness hands no
`codex` context, and a Dockerfile that copies from it does not build; the log is in the row.

Enforced by the build. A Dockerfile that reaches for the contracts or the codex another way
does not build inside the harness.

### 3. The runtime contract

The image prints its catalog, says `ready` first, writes its records to stdout, ends with a
`terminal` (an environment writes it on the grade signal, `SIGUSR1`, which the harness sends
once the system's work has ended; then the harness stops it), and passes the judge. The variables, the envelope, the roles, and each check by
name are written once, next to the schemas in
[telos-contracts](https://github.com/mike-reese/telos-contracts/blob/main/docs/joining-the-harness/README.md).

Enforced at build, once per built commit, by the gate: the harness runs one **conformance
episode** on the image with the same code that runs an arm of an experiment, mounting it with a
counterpart of the other kind (the contracts' stub, unless the build names another), with the
catalog's example configuration and no login copied in. The episode is a run of its own kind in
the store and in `runs/conformance/`. The harness writes the evidence of the episode as one
document the contracts define and hands it to the contracts' judges; the checks are kept in
the version row with the run they came from. Four probes run inside the episode: the config
file `/etc/system/config.json` is owned by root and read-only; `GET /control/` replies 404
from inside the namespace; the agent home `/home/agent` exists in the container under test
(`agent-home`), because in an experiment the harness copies the login files of its computer
into it; the mount at `/workspace` in the environment container is read-only
(`workspace-read-only`). The variables of a system are `SYSTEM_CONFIG` and `ENVIRONMENT_URL`;
of an environment, `ENV_CONFIG`. No container is told its run, arm, key, commit, or a
telemetry directory: each writes its records to stdout, and the harness reads them. An image
built for another contract version is refused by the runner. An image that did not pass is not
offered by the
launch page and is refused by the runner. `telos-contracts judge <kind> <evidence file>` gives the same verdict from the
terminal.

Each catalog, a system's and an environment's, declares `views`, `[]` when the image ships
none: each `{name, title, description}` is a page the image ships that draws its own
container's stdout records. For each declared name, `<image> view <name>` prints one
self-contained HTML document on stdout and exits 0: its scripts and styles inline, nothing
loaded from a network. The page gets the lines of its own container in the arm, and never the
other container's, only by two messages from its parent window, `{"kind": "reset"}` and
`{"kind": "lines", "lines": [...]}`, and its picture is a function of the lines it got since
the last reset. An environment's startup script passes `view` through, as it passes `catalog`.
Enforced at build: the harness runs `view <name>` for each declared view after it reads the
catalog, and a view that prints nothing or exits non-zero fails the check `views`, which names
it. The harness understands nothing in the document.

### 4. A git repository on this computer, and a commit in it

A repository is registered by its kind, its name, and the path of a checkout on this computer.
A version is one commit of that checkout. The harness takes the tree with
`git archive <commit>`. The working tree is never an input; a checkout with changes is not a
refusal, because the changes are not read.

Enforced at register. A path that is not a git repository, or a commit the repository does not
hold, is refused before any build.

### 5. The example configuration runs on its own, within 120 seconds

The conformance episode runs the catalog's example configuration: the harness starts the
image, submits, waits for the system's terminal, stops the system, sends the environment the
grade signal, and waits for its terminal after it. That episode runs at every build. The
example configuration must therefore complete on its own: no login (the harness copies none
into a conformance episode), no model call, no network the image does not carry, and each
phase must end within 120 seconds: the system's work, and the grade. A null form in each slot
is the usual way. A build request may raise the bound; the default is this number, and the
episode's `grade_limit_s` is the same number.

Enforced by the gate at build: an example that needs a credential, or runs past the bound,
fails there (`terminal`, `within-limit` for a system; `graded`, `graded-within-limit` for an
environment). This item says why, so that a new repository does not learn it from a failed
build.

## What the harness gives back

- The tag `<name>:<commit>`, where `<name>` is the name the repository was registered under.
  The harness reads the tag it gave; no label is needed and none is read.
- One version row per build attempt: the commit, the image id and tag, the catalog, the
  checks of the judge, the conformance run that produced them, the build log, and when. Passed
  or not. Rows are append-only; a retry is a new row.
- For a repository that declares views, each view's document kept with the version, at
  `runs/conformance/<version id>/views/<name>.html` in git, and an interface section on each
  arm's run page: one frame per view, the environment's first, each fed its own container's
  lines as they are written, with one replay bar for all of them.
- A place on the launch page, for every version that passed. An environment's catalog
  declares `controls`, its own named keys with permitted values, `{}` when it has none; the
  form renders them once per experiment, apart from the system's, and the harness hands the
  chosen values to the environment in `ENV_CONFIG` as `controls`. The harness knows no key by
  name.
- In every arm and every conformance episode, the system's workspace at `/workspace` in the
  environment container, read-only, from the start of the arm: one host directory, mounted
  read-write into the system container and read-only into the environment container. The
  system writes into it during its work. When the grade signal arrives, the system is stopped
  and the tree is final. An environment that grades code reads it there; one whose tests must
  write copies the tree into a directory of its own container first; one that does not grade
  code ignores the mount. The files are the system's user's; the environment reads them as its
  own user, so an environment must not depend on writing them and a system must not make them
  unreadable to others. No manifest, catalog, or form field selects the mount.
- In every experiment arm, the login files of the harness's computer in the agent home before
  start, the same for every image: `~/.codex/auth.json` to `/home/agent/.codex/auth.json` and
  `~/.claude/.credentials.json` to `/home/agent/.claude/.credentials.json`, one file each,
  only those that exist there, into both containers of the arm. The copy creates the
  directories. The harness records the names it handed (`containers.logins`, the
  `login_handed` rows), never the content. There is no API key and no key variable; the
  provider and the model are the controls of the experiment.
- In every experiment arm, the network to the model provider in both containers, for the
  whole arm: the system's work and the grade. The two containers share one network
  namespace, owned by a holder container that outlives the stop of the system, so an
  environment that calls its model on the grade signal reaches its provider. The logins and
  this network are all a model call needs; the harness hands nothing else. The harness runs
  the holder from the system image with `sleep infinity` as its only process, so a system
  image carries `sleep`; the conformance episode runs the holder too, so an image without it
  fails the build.

## Checklist for a new repository

1. `Dockerfile` at the root; builds with no argument; installs the contracts from the
   `contracts` context and, for a system, copies codex from the `codex` context.
2. `catalog` prints one JSON document and exits 0, with an example configuration that runs on
   its own.
3. The startup script reads the variables of the contract once; the process reads none.
4. `ready` first, records on stdout and nothing else there, `terminal` last, through the
   `Telemetry` library; a system writes the four core measurements before its terminal; an
   environment writes its terminal on `SIGUSR1`, the grade signal, and one more at `SIGTERM`.
5. `telos-experiment build <name> <ref>` prints `passed`: the harness built the image, ran the
   conformance episode, and every check of the judge passed.
6. No `docker/build.sh`, no build argument, no label, no `file://` dependency in the build.
7. The user that runs the agent tool has the home `/home/agent`; the startup script may
   `chown` `/home/agent/.codex` and `/home/agent/.claude` to that user; the example
   configuration needs no login.
8. An environment finds the system's workspace at `/workspace`, read-only; it reads it there
   if it grades code and ignores it if not; it never depends on writing it. The probe
   `workspace_mount` reads the mount's options, and the check `workspace-read-only` needs
   the first to be `ro`.
9. The catalog of either kind declares `views`, `[]` when the image ships none. For each
   declared view, `view <name>` prints one self-contained HTML document that loads nothing and
   draws only the lines it gets by the messages `reset` and `lines`; the check `views` passes.
