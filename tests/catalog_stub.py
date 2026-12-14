"""The two stub catalogs of the observer tests. The runtime double plays them as the output of
`docker run --rm <image> catalog`.

The system catalog has two sections, two forms in one, and one form with one param.
`with_extra_form(name)` adds one more form to the first section, as a new registry entry would.
The environment catalog has two variants, one difficulty param, and one control, `judge`, with
two values. Each declares the measurements the example records of the contracts write, so the
run view draws them: the system its four core measurements.
"""

import json

from telos_contracts import CONTRACT_VERSION, CORE_MEASUREMENTS

NULL = {"name": "null_form", "description": "No model call.", "standard": True, "params": []}
SYSTEM = {
    "contract_version": CONTRACT_VERSION,
    "system_name": "stub-system",
    "system_version": "0.0.0-stub",
    "slots": [
        {
            "name": "alpha",
            "description": "The first section of the stub.",
            "forms": [
                NULL,
                {
                    "name": "beta_form",
                    "description": "A form with one param.",
                    "standard": False,
                    "params": [
                        {
                            "name": "width",
                            "type": "integer",
                            "description": "A width.",
                            "example": 3,
                        }
                    ],
                },
            ],
        },
        {"name": "gamma", "description": "The second section of the stub.", "forms": [NULL]},
    ],
    "controls": {
        "agent_harness": [{"name": "stub-agent", "description": "The stub agent."}],
        "model_id": [{"name": "stub-model", "description": "The stub model."}],
        "reasoning_effort": [
            {"name": "medium", "description": "The standard."},
            {"name": "low", "description": "Less."},
        ],
    },
    "measurements": [
        {"name": name, "description": f"The {name} of the stub.", "role": "cost"}
        for name in CORE_MEASUREMENTS
    ],
    "views": [],
}
ENVIRONMENT = {
    "contract_version": CONTRACT_VERSION,
    "environment_name": "stub-environment",
    "environment_version": "0.0.0-stub",
    "variants": [
        {"name": "one-page", "description": "One page."},
        {"name": "two-pages", "description": "Two pages."},
    ],
    "difficulty": [
        {"name": "stages", "type": "integer", "description": "The count of stages.", "example": 1}
    ],
    "controls": {
        "judge": [
            {"name": "stub", "description": "The stub judge."},
            {"name": "second", "description": "A second judge."},
        ]
    },
    "measurements": [
        {"name": "stages_completed", "description": "The stages done.", "role": "progress"},
        {"name": "score", "description": "The score held now.", "role": "progress"},
    ],
    "views": [],
}


def with_extra_form(name: str) -> dict:
    catalog = json.loads(json.dumps(SYSTEM))
    catalog["slots"][0]["forms"].append(
        {"name": name, "description": "One more form.", "standard": False, "params": []}
    )
    return catalog
