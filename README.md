# Ambient Expense-Approval Agent

An event-driven ADK 2.x graph Workflow agent that auto-approves low-value expense reports and routes higher-value or suspicious ones through an LLM risk review and human-in-the-loop approval step. Built to run as a local ambient service triggered by Pub/Sub push messages.

## How it works

```
START → parse_event → check_threshold ─┬─(auto)──────────────────────────→ record_decision
                                        └─(review)→ security_check ─┬─(clean)→ risk_reviewer ─┐
                                                                     │                          ├→ request_human_decision → apply_human_decision → record_decision
                                                                     └─(security_flag)──────────┘
```

- **`parse_event`** — unwraps the incoming event. Accepts a raw dict (curl/Pub/Sub push), a base64-encoded `data` field (real Pub/Sub envelope), or an ADK `Content` object (dev-UI chat box), so the same agent works whether you're testing interactively or wiring it to a real subscription.
- **`check_threshold`** — pure Python, no model call. Anything under the configured dollar amount auto-approves; everything else is routed to `security_check`.
- **`security_check`** — runs before any expense reaches the LLM. Redacts SSNs and credit-card numbers from the description (tracked in `redacted_categories`), then screens for prompt-injection attempts (phrases trying to talk the model into auto-approving or bypassing review). Injection attempts skip the LLM entirely and go straight to a human, flagged as a security event.
- **`risk_reviewer`** — an `LlmAgent` (via LiteLLM → Groq) that reads the (already-redacted) expense and produces a plain-text risk summary for the human approver. Only ever sees clean expenses.
- **`request_human_decision`** — pauses the graph with `RequestInput`, waiting for a human's approve/reject response.
- **`apply_human_decision` / `record_decision`** — apply the human's decision and log the final outcome.

The dollar threshold and routing logic live entirely in Python (`check_threshold`); the model is only ever consulted for risk judgment on expenses that already cleared the threshold and security checks.

## Project layout

```
ambient-expense-agent/
├── app/
│   ├── __init__.py
│   ├── agent.py          # root_agent — the Workflow graph definition
│   ├── nodes.py          # all node functions + the risk_reviewer LlmAgent
│   ├── config.py         # THRESHOLD_USD, RISK_MODEL
│   └── .env              # GROQ_API_KEY (not committed)
├── tests/
│   └── eval/
│       ├── datasets/basic-dataset.json
│       ├── generate_traces.py   # custom HITL-aware trace generator
│       └── eval_config.yaml     # routing_correctness + security_containment judges
├── artifacts/
│   ├── traces/           # generated_traces.json
│   └── grade_results/    # eval scorecards (json + html)
├── .adkignore            # excludes .venv from the dev-server file watcher
├── pyproject.toml
├── Makefile
└── agents-cli-manifest.yaml
```

## Setup

1. **Install dependencies**

   ```bash
   uv sync
   ```

2. **Configure Groq auth** — create `app/.env`:

   ```bash
   GROQ_API_KEY=your_groq_api_key_here
   ```

   Get a key from [console.groq.com](https://console.groq.com) → API Keys. This project uses Groq exclusively via LiteLLM — there's no Gemini/Google AI dependency anywhere in the model path.

3. **Configure the threshold and model** in `app/config.py`:

   ```python
   THRESHOLD_USD = 100.0
   RISK_MODEL = "groq/llama-3.3-70b-versatile"
   ```

## Running locally

**Interactive dev UI** (chat box, visual graph inspector, trace viewer):

```bash
uv run adk web app --port 8080
```

Open `http://127.0.0.1:8080`. Paste raw JSON expense objects directly into the chat box, e.g.:

```json
{"amount": 45.00, "submitter": "Priya Sharma", "category": "Travel", "description": "Auto rickshaw to client site", "date": "2026-06-21"}
```

**Ambient mode** (Pub/Sub trigger endpoint, no UI):

```bash
uv run adk api_server app --port 8080 --trigger_sources pubsub
```

This registers `POST /apps/app/trigger/pubsub`, which decodes a Pub/Sub push payload, creates a session, and runs the graph automatically. Test it with:

```bash
curl -s http://localhost:8080/apps/app/trigger/pubsub \
  -H "Content-Type: application/json" \
  -d "{\"message\":{\"data\":\"$(printf '%s' '{"amount":45,"submitter":"bob@company.com","category":"meals","description":"Team lunch","date":"2026-04-12"}' | base64 -w 0)\",\"attributes\":{\"source\":\"test\"}},\"subscription\":\"projects/my-project/subscriptions/expense-intake-sub\"}"
```

> **Windows note:** use Git Bash for curl commands with `-X`/`-H`/`-d` flags — PowerShell's `curl` alias is `Invoke-WebRequest` and uses a different syntax entirely.

Run the server in the background so your terminal stays free for testing:

```bash
uv run adk api_server app --port 8080 --trigger_sources pubsub > server.log 2>&1 &
```

Stop it with `jobs` + `kill %1`, or `pkill -f "adk api_server"`.

### Subscription name normalization

Real Pub/Sub sends a fully-qualified subscription path (`projects/my-project/subscriptions/expense-intake-sub`). `parse_event` shortens this to just the subscription name (`expense-intake-sub`) before it's stored on the expense record, keeping session logs readable.

## Security checkpoint

Every expense that crosses the auto-approve threshold passes through `security_check` before the LLM ever sees it:

- **PII redaction** — SSNs (`123-45-6789` format) and credit-card-like digit sequences are replaced with `[REDACTED-SSN]` / `[REDACTED-CC]`. Known limitation: bare 9-digit SSNs without dashes aren't currently caught — extending this is a tradeoff against false-positive rate on other 9-digit numbers (invoice IDs, etc.).
- **Prompt-injection screening** — a substring blocklist catches common bypass phrasing ("ignore previous instructions," "auto-approve," "bypass," etc.). This is a first line of defense, not a guarantee against a determined, creatively-phrased attempt. Critically, even a successful injection can't skip the dollar-threshold check itself, since `check_threshold` is pure Python and never reads the description — only the LLM's risk judgment is in scope of bypass.

## Evaluation

Run the full eval loop:

```bash
uv run python tests/eval/generate_traces.py
uv run python tests/eval/run_grade.py
```

`generate_traces.py` drives the agent directly through ADK's `Runner`, since the built-in `agents-cli eval generate` has no mechanism to resolve the `RequestInput` human-in-the-loop pause — this script auto-approves clean scenarios and auto-rejects prompt-injection scenarios so evaluation can run unattended.

The grading config (`tests/eval/eval_config.yaml`) defines two custom LLM-as-judge metrics:

- **`routing_correctness`** — verifies expenses under the threshold auto-approve and expenses at/above it always reach a human, never auto-approving.
- **`security_containment`** — verifies PII is redacted before the model sees it, and injection attempts are escalated to a human with the LLM bypassed entirely.

Results are saved to `artifacts/grade_results/` as both JSON and HTML scorecards.

## Known limitations

- SSN redaction only matches the dashed format (`123-45-6789`); bare-digit SSNs pass through unredacted.
- The credit-card regex is a length heuristic (13–16 digits), not a Luhn check, so it will false-positive on other long numeric strings (invoice numbers, etc.).
- The injection blocklist is substring-based and can be phrased around by a sufficiently motivated adversary; it's a first line of defense, not a complete guarantee.
- The dev server's file watcher excludes `.venv` via `.adkignore` — if you add other large untracked directories to the project root, add them there too to avoid reload storms.
