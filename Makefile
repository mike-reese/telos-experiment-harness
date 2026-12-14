# `make observe` starts the observer. Set PORT to change the port: `make observe PORT=9000`.
PORT ?= 8765

.PHONY: observe

observe:
	uv run --extra observer telos-experiment observe --port $(PORT)
