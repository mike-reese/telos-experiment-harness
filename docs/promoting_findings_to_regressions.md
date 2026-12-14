# From finding to regression criterion

A previous finding is not a universal invariant. Promotion is a reviewed decision
about a supported scope, comparison, evaluator, and acceptance rule.

Preserve the exploratory or official evidence under its original run ID. Write a
finding note that cites the finished run, states the observed effect and limits,
records fixture exposure, and separates direct observations from interpretation.
An exploratory result can motivate a candidate regression; it does not retroactively
become unbiased or official evidence.

Create a separately versioned `behavioral_regression` definition. Keep the original
control and treatment arms, paired episodes, fixed controls, and evaluator where
appropriate. Declare the covered domain and supported conditions. Choose a rule
before running the changed implementation, including how failures affect acceptance.
Add the note or evidence reference as each criterion's `source_finding` and explain
the threshold in `rationale`. The runner checks that a reference is present; a
reviewer must check that it actually supports the chosen scope and criterion.

Version-1 criteria support a per-condition minimum exact-match mean only. They
require complete execution. They cannot express a paired effect margin, uncertainty
bound, or arbitrary metric. If the finding requires one, extend the explicit
evaluator/criterion contract with tests and documentation before promotion. Never
silently replace the intended guarantee with a weaker supported field.

Lock the regression fixtures and commit the reviewed plan before an official run.
After any shared architecture change, rerun established regression definitions
and retain the new artifacts beside prior runs. Report both arms and incomplete
pairs even if only one condition has an acceptance threshold.

Use prior domains to test retained behavior. Use untouched domains for a separate
generalization experiment and new evidence. Passing a regression says only that
its explicit criteria held within its scope; it does not establish universal truth.
