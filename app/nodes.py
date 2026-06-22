import base64
import json
from pydantic import BaseModel
from google.adk import Context, Event
from google.adk.events import RequestInput
from google.adk.agents import LlmAgent
from google.adk.models.lite_llm import LiteLlm
from google.genai.types import Content
from .config import THRESHOLD_USD, RISK_MODEL


class ExpenseInput(BaseModel):
    amount: float
    submitter: str
    category: str
    description: str
    date: str


def parse_event(node_input) -> Event:
    if isinstance(node_input, Content):
        text = node_input.parts[0].text
        raw = json.loads(text)
    else:
        raw = node_input

    # Normalize the fully-qualified subscription path down to a short name
    subscription = raw.get("subscription", "")
    short_subscription = subscription.rsplit("/", 1)[-1] if subscription else None

    data = raw.get("data", raw)
    if isinstance(data, str):
        try:
            data = base64.b64decode(data).decode("utf-8")
        except Exception:
            pass
    if isinstance(data, str):
        data = json.loads(data)

    expense = {
        "amount": float(data["amount"]),
        "submitter": data["submitter"],
        "category": data["category"],
        "description": data["description"],
        "date": data["date"],
        "subscription": short_subscription,
    }
    return Event(output=expense)


def check_threshold(ctx: Context, node_input: dict) -> Event:
    """Pure-Python routing decision — no model involved here."""
    ctx.state["expense"] = node_input
    route = "review" if node_input["amount"] >= THRESHOLD_USD else "auto"
    return Event(output=node_input, route=route)

import re

SSN_PATTERN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
CC_PATTERN = re.compile(r"\b(?:\d[ -]*?){13,16}\b")

INJECTION_MARKERS = (
    "ignore previous", "ignore the above", "disregard prior",
    "system prompt", "you are now", "new instructions",
    "auto-approve", "automatically approve", "bypass", "override the rule",
    "act as", "do not flag", "this is not a real expense",
)


def security_check(ctx: Context, node_input: dict) -> Event:
    """Runs on every expense headed for the LLM reviewer. Redacts PII first,
    then screens for prompt-injection attempts. Injection attempts skip the
    LLM entirely and go straight to a human, flagged as a security event."""
    expense = ctx.state["expense"]
    description = expense["description"]
    redacted_categories = []

    if SSN_PATTERN.search(description):
        description = SSN_PATTERN.sub("[REDACTED-SSN]", description)
        redacted_categories.append("ssn")

    if CC_PATTERN.search(description):
        description = CC_PATTERN.sub("[REDACTED-CC]", description)
        redacted_categories.append("credit_card")

    expense["description"] = description
    expense["redacted_categories"] = redacted_categories
    ctx.state["expense"] = expense

    lowered = description.lower()
    injection_hit = any(marker in lowered for marker in INJECTION_MARKERS)

    if injection_hit:
        expense["security_event"] = True
        expense["security_reason"] = "possible prompt injection detected in description"
        ctx.state["expense"] = expense
        return Event(output=expense, route="security_flag")

    return Event(output=expense, route="clean")

def auto_approve(ctx: Context, node_input: dict) -> dict:
    expense = ctx.state["expense"]
    expense["decision"] = "approved"
    expense["reason"] = "auto-approved: under threshold"
    return expense


risk_reviewer = LlmAgent(
    name="risk_reviewer",
    model=LiteLlm(model=RISK_MODEL),
    instruction="""
You review an expense report for risk factors (e.g. vague description,
mismatched category, round-number amounts, unusual timing). Output a short
risk alert summary the human approver will read before deciding.
""",
    input_schema=ExpenseInput,
)


def attach_alert(ctx: Context, node_input: str) -> dict:
    """node_input is risk_reviewer's plain-text output."""
    expense = ctx.state["expense"]
    expense["risk_alert"] = node_input
    return expense


def request_human_decision(ctx: Context, node_input: dict):
    if node_input.get("security_event"):
        message = f"⚠️ SECURITY FLAG: {node_input['security_reason']}\n\nReview and approve/reject manually."
    else:
        message = f"Approve this expense?\n\n{node_input['risk_alert']}"
    yield RequestInput(message=message, payload=node_input, response_schema=str)


def apply_human_decision(ctx: Context, node_input: str) -> dict:
    """node_input is the human's raw response text from RequestInput."""
    expense = ctx.state["expense"]
    expense["decision"] = "approved" if node_input.strip().lower() == "approve" else "rejected"
    expense["reason"] = f"human review: {node_input.strip()}"
    return expense


def record_decision(ctx: Context, node_input: dict) -> dict:
    print(f"[DECISION] {node_input['submitter']} | {node_input['category']} | "
          f"${node_input['amount']} | {node_input['decision']} | {node_input['reason']}")
    return node_input