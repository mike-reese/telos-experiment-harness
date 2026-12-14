import pytest
import yaml
from conftest import CARD, COMMIT, ENV_COMMIT, RULE, example_configuration, update_manifest

from telos_experiments.experiment import prepare_stage_workspace, stage_workspace
from telos_experiments.experiment_manifest import (
    load_experiment_manifest,
    parse_experiment_manifest,
)
from telos_experiments.runner import construct_requests, run_experiment
from telos_experiments.validation import (
    ExperimentValidationError,
    load_manifest,
    resolved_manifest,
    sha256,
    validate_experiment,
)


def test_valid_manifest_and_resolved_defaults(smoke):
    experiment = validate_experiment(smoke)
    assert experiment.manifest.experiment_type == "mechanical_test"
    assert len(experiment.episodes) == 3
    resolved = resolved_manifest(experiment)
    assert resolved["episode_source"]["sha256"] == sha256(experiment.fixture_bytes)
    assert resolved["execution"]["strategy"] == "serial"


@pytest.mark.parametrize(
    "changes, expected",
    [
        ({"schema_version": 2}, "schema_version"),
        ({"schema_version": True}, "must be an integer"),
        ({"schema_version": 1.0}, "must be an integer"),
        ({"claim": ""}, "claim"),
        ({"unknown_setting": True}, "unknown_setting"),
        ({"repetitions_per_episode": 0}, "repetitions_per_episode"),
        ({"repetitions_per_episode": True}, "repetitions_per_episode"),
        ({"request_template": "{input.__class__}{condition_value}"}, "request_template"),
        ({"request_template": "{input}"}, "both"),
        ({"request_template": "{input!r}{condition_value}"}, "request_template"),
        ({"model_adapter": {"kind": "hosted"}}, "model_adapter.kind"),
        ({"status": "locked"}, "sha256"),
        ({"execution": {"evidence_mode": "official"}}, "locked"),
        ({"experiment_id": "../escape"}, "experiment_id"),
        ({"randomization": {"condition_order": "shuffle"}}, "seed"),
        ({"artifact_policy": {"preserve_raw": False}}, "preserve_raw"),
        ({"artifact_policy": {"preserve_raw": 1}}, "must be the boolean true"),
        ({"experiment_type": "behavioral_regression"}, "source_finding"),
    ],
)
def test_useful_validation_errors(definition, changes, expected):
    update_manifest(definition, **changes)
    with pytest.raises(ExperimentValidationError, match=expected):
        validate_experiment(definition)


def test_duplicate_yaml_key_rejected(definition):
    with definition.open("a") as stream:
        stream.write("claim: replaced\n")
    with pytest.raises(ExperimentValidationError, match="duplicate YAML key"):
        load_manifest(definition)


def test_fixture_hash_is_enforced(definition):
    update_manifest(definition, episode_source={"path": "episodes.jsonl", "sha256": "0" * 64})
    with pytest.raises(ExperimentValidationError, match="fixture hash does not match"):
        validate_experiment(definition)


@pytest.mark.parametrize(
    "fixture, expected",
    [
        ("", "at least one episode"),
        ('{"id":"a","input":"x","expected":{}}\n', "every declared condition"),
        ('{"id":"a","id":"b","input":"x","expected":{}}\n', "duplicate JSON key"),
        ("\n", "episodes line 1"),
    ],
)
def test_invalid_episodes(definition, fixture, expected):
    definition.with_name("episodes.jsonl").write_text(fixture)
    with pytest.raises(ExperimentValidationError, match=expected):
        validate_experiment(definition)


def test_unique_episode_ids(definition):
    fixture = definition.with_name("episodes.jsonl")
    fixture.write_text(fixture.read_text().splitlines()[0] + "\n" + fixture.read_text())
    with pytest.raises(ExperimentValidationError, match="duplicate episode ID"):
        validate_experiment(definition)


def test_duplicate_conditions_rejected(definition):
    data = yaml.safe_load(definition.read_text())
    data["conditions"][1]["id"] = data["conditions"][0]["id"]
    definition.write_text(yaml.safe_dump(data))
    with pytest.raises(ExperimentValidationError, match="unique IDs"):
        validate_experiment(definition)


def test_pairing_repetitions_and_reproducible_shuffle(smoke):
    experiment = validate_experiment(smoke)
    requests = construct_requests(experiment.manifest, experiment.episodes)
    assert requests == construct_requests(experiment.manifest, experiment.episodes)
    assert len(requests) == 12
    assert len({r.trial_id for r in requests}) == 12
    for episode in experiment.episodes:
        for repetition in (1, 2):
            group = [
                r for r in requests if r.episode_id == episode.id and r.repetition == repetition
            ]
            assert {r.condition_id for r in group} == {"plain", "marked"}
            for request in group:
                assert len(request.messages) == 1
                assert request.messages[0].content == episode.expected[request.condition_id]


def test_request_template_whitespace_is_preserved(definition):
    update_manifest(definition, request_template="  {condition_value}{input}\n")
    experiment = validate_experiment(definition)
    requests = construct_requests(experiment.manifest, experiment.episodes)
    assert all(r.messages[0].content.startswith("  ") for r in requests)
    assert all(r.messages[0].content.endswith("\n") for r in requests)


def test_retired_cannot_run(definition, tmp_path):
    update_manifest(definition, status="retired")
    validate_experiment(definition)  # Still inspectable.
    with pytest.raises(ExperimentValidationError, match="retired"):
        run_experiment(definition, tmp_path / "runs")


# The experiment manifest: the two pairs


def experiment_data(**changes) -> dict:
    data = {
        "kind": "experiment",
        "experiment_id": "E001",
        "card": CARD,
        "initial_workspace": None,
            "stages": [{"name": "stage-1", "task": "Solve the puzzle.",
                    "task_requirements": None}],
        "seed": 1,
        "variable": "none",
        "repeats": 1,
        "arms": {"control": example_configuration()},
        "environment": {"repository": "telos-sim-puzzle", "commit": ENV_COMMIT,
                        "variant": "word-on-page", "difficulty": {}, "controls": {},
                        "grade_limit_s": 10},
        "system": {"repository": "telos-core", "commit": COMMIT},
        "decision_rule": RULE,
    }  # fmt: skip
    data.update(changes)
    return data


def parse(data: dict):
    return parse_experiment_manifest(yaml.safe_dump(data, sort_keys=False).encode(), "E001")


def test_the_pairs_parse_and_the_arm_spec_carries_them():
    manifest = parse(experiment_data())
    assert (manifest.system.repository, manifest.system.commit) == ("telos-core", COMMIT)
    assert manifest.environment.repository == "telos-sim-puzzle"
    declared = {"system": frozenset({"total_tokens"}), "environment": frozenset()}
    spec = manifest.arm_spec(
        "control", manifest.stages[0], "telos-core:x", "telos-sim-puzzle:y", (), declared
    )
    assert (spec.system_image, spec.environment_image) == ("telos-core:x", "telos-sim-puzzle:y")
    assert spec.logins == () and spec.probes == () and spec.declared == declared
    assert spec.time_limit_s == 600.0 and spec.task == "Solve the puzzle."
    assert spec.environment_config == {"variant": "word-on-page", "seed": 1, "difficulty": {},
                                       "controls": {}}  # fmt: skip
    assert spec.configuration["slots"]["selection"]["params"] == {"token_budget": 2000}


def test_stage_reviewer_mode_changes_only_the_stage_environment_config():
    data = experiment_data(schema_version=3, stages=[
        {"name": "stage-1", "task": "Build", "task_requirements": None},
        {"name": "stage-2", "task": "Convert", "task_requirements": None,
         "environment_variant": "workspace_rust"},
    ])
    manifest = parse(data)
    first = manifest.arm_spec("control", manifest.stages[0], "system:one", "review:one", (), {})
    second = manifest.arm_spec("control", manifest.stages[1], "system:one", "review:one", (), {})
    assert first.environment_config["variant"] == "word-on-page"
    assert second.environment_config["variant"] == "workspace_rust"
    assert first.environment_image == second.environment_image == "review:one"


def test_stage_reviewer_mode_requires_manifest_version_three():
    data = experiment_data(stages=[
        {"name": "stage-1", "task": "Build", "task_requirements": None,
         "environment_variant": "workspace_rust"}
    ])
    with pytest.raises(ExperimentValidationError, match="schema_version 3"):
        parse(data)


def test_workspace_carries_into_stage_with_a_different_reviewer_mode(tmp_path):
    first = stage_workspace(tmp_path, 1, "control")
    first.mkdir(parents=True)
    (first / "state.txt").write_text("persisted ontology")
    prepare_stage_workspace(tmp_path, 2, "control")
    actual = (stage_workspace(tmp_path, 2, "control") / "state.txt").read_text()
    assert actual == "persisted ontology"


def test_a_manifest_with_an_image_is_refused():
    with pytest.raises(ExperimentValidationError, match="image"):
        parse(experiment_data(system={"image": "telos-core:x", "commit": COMMIT}))
    with pytest.raises(ExperimentValidationError, match="image"):
        parse(experiment_data(environment={"image": "e:x", "commit": ENV_COMMIT,
                                           "variant": "v", "difficulty": {},
                                           "controls": {}, "grade_limit_s": 10}))  # fmt: skip


def test_a_short_commit_or_a_bad_repository_name_is_refused():
    with pytest.raises(ExperimentValidationError, match="commit"):
        parse(experiment_data(system={"repository": "telos-core", "commit": "abc123"}))
    with pytest.raises(ExperimentValidationError, match="repository"):
        parse(experiment_data(system={"repository": "Telos", "commit": COMMIT}))


def test_a_conformance_manifest_parses_and_a_manifest_of_another_kind_is_refused():
    manifest = parse(experiment_data(kind="conformance"))
    assert manifest.kind == "conformance"
    with pytest.raises(ExperimentValidationError, match="kind"):
        parse(experiment_data(kind="build"))


def test_a_group_reference_requires_its_definition(tmp_path):
    path = tmp_path / "experiments/E001/manifest.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(yaml.safe_dump(experiment_data(group_id="G001", schema_version=2)))
    with pytest.raises(ExperimentValidationError, match="invalid group"):
        load_experiment_manifest(path)


def test_group_membership_requires_manifest_schema_version_two():
    with pytest.raises(ExperimentValidationError, match="schema_version 2"):
        parse(experiment_data(group_id="G001"))
