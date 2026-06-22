.PHONY: dev ambient test lint generate-traces grade

dev:
	uv run adk web app --port 8080

ambient:
	uv run adk api_server app --port 8080 --trigger_sources pubsub

test:
	uv run pytest

lint:
	uv run ruff check .

generate-traces:
	uv run python tests/eval/generate_traces.py

grade:
	uv run python tests/eval/run_grade.py
