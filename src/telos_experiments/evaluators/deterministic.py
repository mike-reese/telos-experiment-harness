from ..manifest import Condition
from ..protocols import Evaluation, ModelResponse
from ..validation import Episode


class DeterministicEvaluator:
    identity = "deterministic_exact_match:1"

    def evaluate(
        self, episode: Episode, condition: Condition, response: ModelResponse
    ) -> Evaluation:
        expected = episode.expected[condition.id]
        return Evaluation(
            scores={"exact_match": float(response.text == expected)},
            observations={"expected": expected, "actual": response.text},
        )
