# Telos Testing Invariants

**Status:** CURRENT TEST-DESIGN AUTHORITY

**Version:** 1.0.0

Purpose trace: These rules make tests provide fast and useful evidence about
real behavior. They serve O11 and O12.

## Provenance

This file promotes the rules from the preserved pre-iterative file:

`archive/2026-08-24-pre-iterative/prior-live/TESTING_INVARIANTS.md`

The root file is current authority. The archived file remains evidence.

## Tests must

### Check one functional signal

Each test checks one functional signal. A failure must identify one failed
behavior.

### Stay fast

Functional tests use small information sets. They must support fast iteration.

### Keep scale checks separate

Functional tests do not contain scale checks. A separate scale activity owns
load, volume, and growth tests.

### Use narrow fixtures

Use one small fixture or a small related fixture set. Link each fixture to the
applicable component contract.

The system's meaning must guide the fixture design.
Start from accepted meaning and the declared outcome. State which decision the context must guide.
Then choose the smallest fixture that checks the required action and effect.
When accepted meaning changes, review affected fixtures. Keep prior results linked to their original meaning and State.

Fixtures are INPUTs only. 
We do not create Fixtures of data being passed through the system naturally. We only create fixtures for inputs that elicit the behavior we are testing for.

### Use real behavior

Use real components and real data flow. Test the real path from input through
the related output.

Unit tests must also use representative fixture data.

### Check affected scope

Check each affected component across its applicable behavior. Also check its
direct preceding and next components.

Do not check unrelated components without an effect path.

## Tests must not

### Use mocks

Do not use mocks. Mocks do not provide the required real-path evidence.

### Compare exact bytes

Do not compare Git commit IDs, file hashes, database bytes, or other exact
byte representations.

Compare public behavior and logical results.

### Validate document text changes

Do not test document hashes or exact document text.

### Replace behavior with property checks

Do not treat a simple property check as proof of functional behavior.

Use known input and check the required output through the real component path.

### Write tautological tests

Do not write a test that passes by construction. A test is tautological when
the expected value is derived by the same code, the same rule, or the same
fixture that produced the actual value, so the assertion cannot fail.

Forms of it: asserting that an input equals itself after a pass through the
component; computing the expected value with the function under test;
asserting a stub returned what the test told it to return; asserting a
constant against the constant's own definition.

Derive the expected value from the accepted meaning, stated in the test as a
literal or a small independent computation. If the component were wrong, the
test must fail.
