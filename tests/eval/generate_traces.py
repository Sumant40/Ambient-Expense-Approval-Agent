"""Run local expense scenarios, automate HITL, and emit grader-ready traces."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
from typing import Any

from google.adk import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from app.agent import root_agent

REQUEST_INPUT_FUNCTION = "adk_request_input"
DEFAULT_DATASET = Path("tests/eval/datasets/basic-dataset.json")
DEFAULT_OUTPUT = Path("artifacts/traces/generated_traces.json")


def load_local_env(path: Path = Path("app/.env")) -> None:
    """Load local development variables without overwriting the shell."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def jsonable(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json", exclude_none=True)
    if isinstance(value, dict):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    return value


def node_name(event: Any) -> str:
    info = getattr(event, "node_info", None)
    for attribute in ("name", "node_name"):
        value = getattr(info, attribute, None)
        if value:
            return str(value)
    return str(getattr(event, "author", None) or root_agent.name)


def serialize_event(event: Any) -> dict[str, Any] | None:
    """Convert an ADK event into the Agent Platform trace event shape."""
    author = "user" if getattr(event, "author", None) == "user" else node_name(event)
    content = getattr(event, "content", None)
    if content is not None and getattr(content, "parts", None):
        serialized_content = content.model_dump(mode="json", exclude_none=True)
    elif getattr(event, "output", None) is not None:
        serialized_content = {
            "role": "model",
            "parts": [
                {
                    "text": json.dumps(
                        {"node": node_name(event), "output": jsonable(event.output)},
                        sort_keys=True,
                    )
                }
            ],
        }
    else:
        state_delta = jsonable(
            getattr(getattr(event, "actions", None), "state_delta", None)
        )
        if not state_delta:
            return None
        serialized_content = {
            "role": "model",
            "parts": [
                {
                    "text": json.dumps(
                        {"node": node_name(event), "state_delta": state_delta},
                        sort_keys=True,
                    )
                }
            ],
        }
    return {"author": author, "content": serialized_content}


def pending_requests(events: list[Any]) -> list[tuple[str, str, dict[str, Any], str]]:
    pending = []
    for event in events:
        content = getattr(event, "content", None)
        for part in getattr(content, "parts", None) or []:
            call = getattr(part, "function_call", None)
            if call and call.name == REQUEST_INPUT_FUNCTION:
                pending.append(
                    (call.id, call.name, dict(call.args or {}), event.invocation_id)
                )
    return pending


def approval_for(request_args: dict[str, Any]) -> str:
    payload = request_args.get("payload") or {}
    return "reject" if payload.get("security_event") else "approve"


async def run_case(case: dict[str, Any]) -> dict[str, Any]:
    service = InMemorySessionService()
    runner = Runner(node=root_agent, app_name="app", session_service=service)
    user_id = "local-eval"
    session_id = case["eval_case_id"]
    await service.create_session(
        app_name=runner.app_name, user_id=user_id, session_id=session_id
    )

    events = []
    prompt = types.Content.model_validate(case["prompt"])
    async for event in runner.run_async(
        user_id=user_id,
        session_id=session_id,
        new_message=prompt,
        yield_user_message=True,
    ):
        events.append(event)

    answered_interrupts = set()
    while True:
        requests = [
            request
            for request in pending_requests(events)
            if request[0] not in answered_interrupts
        ]
        if not requests:
            break

        invocation_id = requests[0][3]
        response_parts = []
        for interrupt_id, function_name, args, request_invocation_id in requests:
            if request_invocation_id != invocation_id:
                raise RuntimeError("Multiple pending invocations in one eval case")
            answered_interrupts.add(interrupt_id)
            response_parts.append(
                types.Part(
                    function_response=types.FunctionResponse(
                        id=interrupt_id,
                        name=function_name,
                        response={"result": approval_for(args)},
                    )
                )
            )

        async for event in runner.run_async(
            user_id=user_id,
            session_id=session_id,
            invocation_id=invocation_id,
            new_message=types.Content(role="user", parts=response_parts),
            yield_user_message=True,
        ):
            events.append(event)

    await runner.close()

    trace_events = [
        serialized for event in events if (serialized := serialize_event(event))
    ]
    agents = {
        event["author"]: {
            "agent_id": event["author"],
            "instruction": "Local ADK expense workflow trace participant.",
        }
        for event in trace_events
        if event["author"] != "user"
    }
    agents.setdefault(
        root_agent.name,
        {
            "agent_id": root_agent.name,
            "instruction": "Route expenses through threshold and security controls.",
        },
    )

    final_output = next(
        (
            jsonable(event.output)
            for event in reversed(events)
            if isinstance(getattr(event, "output", None), dict)
            and "decision" in event.output
        ),
        {"decision": "unknown", "reason": "No final decision event found"},
    )

    return {
        **case,
        "responses": [
            {
                "response": {
                    "role": "model",
                    "parts": [{"text": json.dumps(final_output, sort_keys=True)}],
                }
            }
        ],
        "agent_data": {
            "agents": agents,
            "turns": [{"turn_index": 0, "events": trace_events}],
        },
    }


async def generate(dataset_path: Path, output_path: Path) -> None:
    load_local_env()
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    generated = []
    for case in dataset["eval_cases"]:
        print(f"Running {case['eval_case_id']}...", flush=True)
        generated.append(await run_case(case))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps({"eval_cases": generated}, indent=2), encoding="utf-8"
    )
    print(f"Saved {len(generated)} traces to {output_path}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    asyncio.run(generate(args.dataset, args.output))


if __name__ == "__main__":
    main()