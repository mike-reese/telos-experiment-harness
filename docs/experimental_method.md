# Experimental method

An experiment is one interpretable causal contrast, not one code change. It may
need many files. Define one precise claim, one independent variable, at least two
conditions, explicit controls and scope, stop conditions, paired episodes, an
evaluator, and acceptance criteria when appropriate.

1. **Commit to one interpretable claim.** State what observation could support or
   challenge it. Do not combine unrelated causal questions into one experiment.
2. **Declare what may change.** Name the independent variable and its condition
   values. Use the same episode in every arm and repetition.
3. **Declare what must remain fixed.** Specify shared inputs, construction,
   evaluator, model settings, environment, and trial policy. Check those controls
   in the implementation; listing them does not enforce them.
4. **Declare what discovery invalidates the experiment.** Write stop rules before
   evidence collection. Include confounds, fixture leakage, changed definitions,
   and loss of the intended contrast where relevant.
5. **Do not silently incorporate scope-changing discoveries.** Stop affected
   evidence collection or interpretation. Keep the original run, including failures.
6. **Preserve those discoveries as candidates for later experiments.** Record
   them in a separate research note linked to the finished run. Do not rewrite
   its manifest or results after seeing the outcome.
7. **Freeze official fixtures before collecting evidence.** Lock the manifest,
   pin the SHA-256 of the fixture bytes, and commit definitions and implementation.
   Review the plan before execution. The runner rejects dirty official checkouts.
   The experiment kind (`docs/experiment_mode.md`) checks that the Telos image is
   built at the commit the manifest names before it writes a run.
8. **Do not use development fixtures as unbiased evidence.** Iteration teaches
   developers about the fixtures. A locked copy does not undo that exposure.
9. **Rerun established regression suites after shared architecture changes.**
   Shared prompt construction, evaluator, isolation, and adapter changes can alter
   old behavior. Preserve each new run beside the previous evidence.
10. **Retain both control and treatment arms in behavioral regressions.** Testing
    only a previously successful treatment loses the causal contrast and can hide
    drift in the control. Repeated trials stay paired by episode and repetition.
11. **Use prior domains for regression and untouched domains for new generalization
    evidence.** Reusing a familiar domain cannot establish new generalization.

## Run purpose and evidence

`execution.evidence_mode` distinguishes exploratory from official collection.
Exploratory runs support debugging and finding candidates. Official runs follow
a reviewed, frozen plan. "Official" is provenance discipline, not automatic proof.

`experiment_type` states the intended task:

- `mechanical_test`: validate software mechanics. The Phase 0 smoke test belongs here.
- `behavioral_regression`: check an explicit, scoped prior finding after changes.
- `generalization`: collect new evidence on declared, previously untouched scope.

These axes are independent. A future generalization experiment can have exploratory
development runs before its official collection. Do not relabel old development
evidence as official after seeing favorable results.

## Pairing, summaries, and failure handling

The serial runner constructs every episode × repetition × condition. Seeded
randomization changes condition order within each pair or multi-arm block, not
episode order. Each trial gets a new adapter and evaluator. No prior response is
included in the next request.

Summaries report counts and descriptive means. Repetitions are repeated observations
of the same episode, not independent new episodes. Per-episode means are retained.
Paired differences use the first declared condition as baseline and only complete
pairs; incomplete-pair counts remain visible. There are no significance tests,
confidence intervals, power calculations, or automatic scientific conclusions.

Means over successful trials are explicitly descriptive. Failures and skipped
trials are never imputed as ordinary numeric scores or dropped from denominators.
An incomplete run cannot meet acceptance criteria. Threshold failure can coexist
with technically completed execution; inspect both status and acceptance.

The harness enforces structural validation, fixture hashes, fresh adapter instances,
error policy, and official provenance gates. Natural-language scope/stop rules need
human review. It cannot infer confounding, fixture contamination, domain novelty,
or a meaningful claim. If a scope rule triggers, stop and record the reason in a
separate research note; an in-process interruption can preserve an aborted run.
