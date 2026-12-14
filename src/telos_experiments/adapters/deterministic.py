from ..protocols import ModelRequest, ModelResponse


class DeterministicAdapter:
    """Echo the constructed user message. A fresh instance serves one trial."""

    identity = "deterministic_echo:1"

    def generate(self, request: ModelRequest) -> ModelResponse:
        text = request.messages[0].content
        return ModelResponse(text=text, raw={"text": text, "finish_reason": "complete"})
