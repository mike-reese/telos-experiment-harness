# Creating an experiment after Phase 0

The first real Level 0 experiment is deferred. This guide describes the process;
it does not define its claim, treatments, domains, or outcomes.

1. Write one precise claim and its scope. Name one independent variable and at
   least two conditions. List fixed controls, invalidating discoveries, and stop
   conditions. Decide what observations would support or challenge the claim.
2. Choose the experiment type and start in exploratory mode. Create a versioned
   manifest and small development fixtures under a new `experiments/<id>/` folder.
3. Review whether the existing request, episode, adapter, evaluator, and acceptance
   contracts express the plan faithfully. Phase 0 supports only echo/exact-match.
   A real LLM experiment needs separately authorized provider/evaluator work.
   Do not reinterpret the scientific requirement to fit a mechanical stub.
4. Implement required backend behavior under `src`, with focused mechanical tests.
   Keep fixture construction and analysis out of the canonical runner. A notebook
   may configure and launch the backend, then inspect saved artifacts.
5. Validate the manifest and run development fixtures. Inspect both arms, failures,
   pairing, raw requests, raw outputs, and evaluator behavior. Revise the plan
   openly; preserve scope-changing discoveries as later experiment candidates.
6. Freeze a reviewed official fixture set before collecting evidence. Do not
   represent exposed development fixtures as unbiased evidence. Compute its hash
   with `sha256sum experiments/<id>/episodes.jsonl`, set `episode_source.sha256`,
   lock the manifest, set official mode, and commit the plan and implementation.
7. Run from a clean editable checkout. Preserve all artifacts, including unfavorable
   results. Verify actual controls and natural-language stop rules manually.
8. Interpret only the declared scope. Report uncertainty and failures. The built-in
   descriptive summary does not supply a scientific inference procedure.

When the plan or fixtures change, use a new experiment version and a new run. When
the claim or causal contrast changes, make a separate experiment. After shared
architecture changes, run all established behavioral regressions as well as the
mechanical suite. Each arm of an experiment of the Telos program runs in a fresh
pair of containers; see [isolation](isolation.md).
