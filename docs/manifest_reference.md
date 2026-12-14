# Manifest version 1

This page describes the manifest of the Phase 0 smoke experiment (`kind` absent). The
manifest of an experiment of the Telos program (`kind: experiment`) is described in
[experiment mode](experiment_mode.md).

The executable, fully documented example is
[`experiments/smoke/manifest.yaml`](../experiments/smoke/manifest.yaml).
Run `telos-experiment describe experiments/smoke/manifest.yaml` to see resolved
defaults and the fixture hash. Paths in the resolved manifest point into its run
directory. `manifest.source.yaml` also preserves the exact submitted bytes.

Unknown fields, duplicate YAML keys, blank required descriptions, unsafe IDs,
duplicate condition IDs/values, and unsupported implementations are rejected.
YAML strings that resemble booleans or numbers must be quoted where a string is
required. The supported schema version is integer `1`. There is no dynamic plugin loading.

| Field | Meaning / constraints |
| --- | --- |
| `schema_version` | Integer `1`. |
| `experiment_id` | Safe path component: letters/digits first, then letters/digits, `_`, `.`, `-`; max 80 characters. |
| `experiment_version` | Nonempty, quoted version string. Change when the scientific plan or fixtures change. |
| `title` | Human-readable name. |
| `experiment_type` | `mechanical_test`, `behavioral_regression`, or `generalization`. |
| `status` | `draft`, `locked`, or `retired`. Retired definitions can be read but cannot run. |
| `claim`, `scope` | One precise claim and its explicit applicability limits. |
| `independent_variable` | `name` and `description`. |
| `conditions` | At least two `{id, description, value}` objects. `value` is an exact string and can be empty. |
| `controls` | Nonempty list of fixed-factor descriptions. |
| `stop_conditions` | Nonempty list of human-reviewed rules; not executable expressions. |
| `episode_source` | `path`, relative to source manifest or absolute; optional `sha256`. Locked manifests require the hash. |
| `request_template` | Common template with both `{input}` and `{condition_value}`. No other fields, format specs, conversions, or expressions. Literal braces use `{{` and `}}`. |
| `model_adapter` | `{kind: deterministic_echo, version: "1"}` only. |
| `evaluator` | `{kind: deterministic_exact_match, version: "1"}` only. |
| `repetitions_per_episode` | Positive integer; each condition executes in each repetition. |
| `execution` | `evidence_mode: exploratory` (or `official`), `strategy: serial`, `on_error: continue` (or `stop`). |
| `randomization` | `condition_order: declared` with no seed, or `condition_order: shuffle` with integer `seed`. |
| `acceptance_criteria` | Optional list described below. |
| `artifact_policy` | `preserve_raw: true`; disabling it is unsupported. |
| `notes` | Optional string, defaults to empty. |

Execution, randomization, criteria, artifact policy, and notes have the defaults
shown above. Adapter/evaluator objects are required; their fields have the sole
supported identity as defaults. A locked manifest with a wrong fixture hash fails
validation even for an exploratory run.

## Episodes and construction

UTF-8 JSONL contains one episode per line, with exactly these fields:

```json
{"id":"sample","input":"example","expected":{"plain":"example","marked":"[probe] example"}}
```

Episode IDs are unique. `input` is an exact string; no trimming or Unicode
normalization is applied. `expected` maps every condition ID to its exact expected
response. This fixture shape belongs to the sole Phase 0 evaluator; it is not an
ontology. New task/evaluator shapes will require a deliberate contract/schema
decision, not an arbitrary extension dictionary.

The common template substitutes the episode input and condition value into one
user message. The adapter sees that fully constructed request, its trial ID,
episode ID, condition ID, and repetition number. It never receives expected answers.
The echo adapter returns that message unchanged. Exact match scores are 0 or 1.

## Acceptance criteria

Each criterion contains `id`, `condition`, `metric: exact_match`, `minimum_mean`
(0–1), `rationale`, and optional `source_finding`. Criteria IDs must be unique.
Behavioral regressions require at least one criterion and a source-finding reference
for each. Every referenced condition must exist. A threshold is applied to the
condition's mean across episode repetitions, only if every trial succeeded.

This is a small absolute-mean criterion, not a statistical contrast test. Paired
differences are descriptive. If a future finding needs a difference threshold,
uncertainty bound, or another metric, add explicit reviewed support first. Do not
substitute a weaker criterion to fit this schema. Keeping both arms is mandatory
even when the acceptance rule targets one arm.

## Official-run gate

Set `status: locked`, supply the exact fixture SHA-256, set
`execution.evidence_mode: official`, then commit the reviewed definition and code.
The executing package and tracked manifest/fixtures must be in the same clean Git
checkout. Use an editable install. A missing commit, dirty worktree, untracked or
ignored required input, or changed provenance during execution fails the gate.
`validate` checks definitions; the run command performs the provenance gate.
