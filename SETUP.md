# Setup

## 1. Install

You need Python 3.10 or newer. Check with `python3 --version`.

```bash
git clone https://github.com/rubianaseem/inbound-lead-router-n8n-to-python.git
cd inbound-lead-router-n8n-to-python
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

## 2. Run on the sample data

```bash
python route_leads.py --reset-state
pytest -q
```

No keys needed. Everything external is mocked from files in `data/`. Results land in `out/`:

| File | What it is |
|---|---|
| `routing_decisions.csv` | One row per real lead: score, tier, outcome, owner, reason |
| `hubspot_upserts.json` | The exact payloads the n8n upsert node would send |
| `slack_messages.md` | Every Slack message, with channel |
| `junk_and_duplicates.csv` | Dropped rows and why |
| `errors.csv` | Leads that failed, and at which node |
| `run_log.jsonl` | One line per lead per node, for debugging |
| `state.json` | Which submissions are done and each round-robin pointer |

Run it again without `--reset-state` and every lead is skipped. That is the idempotency check working.

## 3. Optional: Claude for the "why you" line

```bash
cp .env.example .env      # then paste your key into .env
export $(grep -v '^#' .env | xargs)
python route_leads.py --reset-state
```

`rationale_source` in `routing_decisions.csv` says `claude` or `template`. If the call fails, the script falls back to the template and says so. Set `ANTHROPIC_MODEL` to change model.

## 4. Real data sources

**Form submissions.** Export from HubSpot (Marketing > Forms > Submissions > Export), Typeform or your webhook log. Pass it with `--input your_file.csv`. If your column names differ, edit `nodes.normalise`.

**HubSpot lookups (read-only).** Create a private app (Settings > Integrations > Private Apps) with scopes `crm.objects.contacts.read` and `crm.objects.companies.read`. Then:

```bash
export HUBSPOT_TOKEN=pat-...
python route_leads.py --input your_file.csv
```

The CRM lookups now hit HubSpot's search API with retries on 429 and 5xx. Nothing is written back. To import the results, open `hubspot_upserts.json` or `routing_decisions.csv` and use HubSpot's import (match on email), or add a write call in `nodes.build_upsert` once you trust the output.

**Rep roster.** Copy `data/sample_owners.csv`, use your HubSpot owner ids and Slack member ids, and keep `ooo` and `open_leads_today` current. Pass it with `--owners`.

**Slack.** Create an incoming webhook (api.slack.com/apps > Incoming Webhooks), then:

```bash
export SLACK_WEBHOOK_URL=https://hooks.slack.com/services/...
python route_leads.py --send-slack
```

A webhook posts to one channel, so the intended channel is shown in brackets at the start of each message.

**n8n.** Import `workflows/inbound-lead-routing.n8n.json` (Workflows > Import from File). Reconnect the credentials (ids are redacted), set your Google Sheet and list ids, and run it with a test submission. To run both side by side, add an HTTP Request or Execute Command node that sends the same payload to this script and compare outputs before you switch one off.

## 5. Extend it with an AI coding tool

Open the folder in Cursor, Claude Code, Codex CLI or Grok and ask for one change at a time, for example:

- "Add a Salesforce adapter next to HubSpotCRM in adapters.py using simple-salesforce, same two methods."
- "Add a weighted round robin where each rep has a weight column in sample_owners.csv. Add a test."
- "Wrap run_batch in a FastAPI POST endpoint so n8n can call it."

Ask it to run `pytest -q` and `python route_leads.py --node-map` after each change.

## 6. CI

`ci/tests.yml` runs the tests on every push. To switch it on, move it to `.github/workflows/tests.yml` and push.

## Troubleshooting

| Problem | Fix |
|---|---|
| Every lead says "skipped" | It already ran. Add `--reset-state` |
| `KeyError: 'Email'` | Your CSV headers differ. Edit `nodes.normalise` |
| A real lead lands in junk | Check `junk_tokens` and `junk_domains` in `config/routing_rules.json` |
| Lead queued with "no territory" | The country is missing or not in `country_aliases` or `regions` |
| HubSpot 401 | Token wrong or missing a scope. 401s are not retried on purpose |
| HubSpot 429 | Rate limit; the script retries with backoff. For big files, run in smaller batches |
| `ModuleNotFoundError: anthropic` | `pip install -r requirements.txt`, or unset `ANTHROPIC_API_KEY` |
