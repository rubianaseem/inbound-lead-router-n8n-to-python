# Details

## Node map: n8n node to Python

Run `python route_leads.py --node-map` to print this from the live workflow file. The test `test_every_n8n_node_has_a_python_equivalent` fails if someone adds a node to the n8n export without mapping it.

| n8n node | Type | Python | Note |
|---|---|---|---|
| Form Webhook | Webhook | `config.read_submissions` | One CSV row stands in for one webhook body |
| Respond to Webhook | Respond to Webhook | run summary | n8n answers 202 at once; the script prints a summary at the end |
| Normalise Fields | Set | `nodes.normalise` | Field renames, email lower-case, country aliases |
| Validate and Flag Junk | Code | `nodes.flag_junk` | Returns reasons, not just true/false |
| Is Junk? | IF | `if reasons:` in `run_batch` | |
| Append Junk to Sheet | Google Sheets | `out/junk_and_duplicates.csv` | |
| Dedupe In Batch | Remove Duplicates | `nodes.dedupe_in_batch` | Keeps a record of what was merged; n8n drops it |
| Search HubSpot Contact | HTTP Request | `HubSpotCRM.search_contact` | Mock reads `sample_crm_contacts.csv` |
| Search HubSpot Company by Domain | HTTP Request | `HubSpotCRM.company_owner` | Skipped for free-mail domains |
| Merge CRM Context | Merge | `nodes.merge_crm_context` | Contact owner beats account owner |
| Enrich Company | HTTP Request (retry, continue on fail) | `with_retries` + `nodes.apply_enrichment` | Fills country if the form left it blank |
| Score Lead | Code | `nodes.score_lead` | Weights live in `config/routing_rules.json` |
| Route by Tier | Switch | `if tier == "C"` | |
| Add to Nurture List | HTTP Request | nurture upsert payload | |
| Resolve Territory | Code | `nodes.resolve_territory` | Enterprise pool by employee count, then region |
| Get Owner Availability | Google Sheets | `config.load_owners` | Rep roster with OOO and daily cap |
| Assign Owner | Code | `nodes.assign_owner` | Existing owner, then round robin, then queue |
| Upsert HubSpot Contact | HTTP Request | `nodes.build_upsert` | Written to `out/hubspot_upserts.json`, not sent |
| Has Owner? | IF | `if owner:` | |
| Slack Alert Owner | Slack | `nodes.slack_owner_alert` | Optional Claude "why you" line |
| Slack RevOps Queue | Slack | `nodes.slack_queue_alert` | |
| Error Trigger | Error Trigger | `try/except` per lead | |
| Slack Error Alert | Slack | `nodes.slack_error_alert` | Names the failing node |

## Keep it in n8n, or move it to Python?

Neither is better in general. This is how I would decide for a GTM workflow.

| Question | n8n wins when | Python wins when |
|---|---|---|
| Testing | You can check it by running one test submission | Logic has many branches (OOO, caps, territories) and you need to prove each one. Here, 12 tests run in under a second |
| Retries | Built-in Retry On Fail is enough | You need backoff that differs by error type, or a lead that failed to be retried next run |
| Idempotency | The trigger never fires twice | Forms resubmit, webhooks replay, and a double Slack ping or double owner change costs trust. `state.json` makes reruns safe |
| Logging | The execution list is enough for the team | You want a per-lead, per-node trail you can search or ship to a warehouse (`out/run_log.jsonl`) |
| Versioning | One owner, few changes | Several people edit routing rules and you want pull requests and diffs on the logic, not on canvas coordinates |
| Who maintains it | Ops people who do not code | Someone comfortable with a terminal and Git |
| Speed to change | A new Slack channel or field mapping | A new scoring rule that must not break the other six |

My rule of thumb: keep the trigger and simple glue in n8n, move the decision logic (scoring, assignment) to Python once it has more than a few branches. A common middle ground is n8n calling this script through an Execute Command or HTTP node.

## Cost

With no API key the run costs nothing. With Claude switched on, it makes one short call per assigned lead (about 300 tokens in, 50 out). Enrichment and HubSpot calls follow your own plan limits; the HubSpot search API allows a limited number of requests per second, which is why lookups retry on 429.

## Swap the stack

| Piece here | Swap for |
|---|---|
| HubSpot search | Salesforce SOQL query on Lead and Account (`simple-salesforce`) |
| Mock enrichment | Clearbit, Apollo, ZoomInfo or a Clay table export |
| Google Sheet rep roster | HubSpot owners API plus a custom OOO property, or Salesforce users |
| Slack | Microsoft Teams incoming webhook |
| `state.json` | A small database table (Postgres, BigQuery) keyed by submission id |
| Claude | Any model with an SDK; only `rationale.py` changes |

## Customise for your stack

- Territories, enterprise threshold, free-mail and junk lists, and scoring weights: `config/routing_rules.json`.
- Reps, pools, OOO and caps: `data/sample_owners.csv` (or your own file with `--owners`).
- Your form field names: `nodes.normalise` maps form labels like "First Name" to CRM names.
- Custom HubSpot properties used in the payload: `lead_score_inbound`, `lead_tier_inbound`, `inbound_route`. Create them or rename them in `nodes.build_upsert`.

## How this runs today (and what production would add)

Today it is a batch script you run by hand on a CSV. It reads HubSpot if you give it a token, but never writes. Slack posts only with `--send-slack`. State lives in a local JSON file.

Production would add: a real webhook endpoint (FastAPI or a cloud function) or n8n handing each submission to the script; the HubSpot upsert switched on with a write-scoped token; owner load counted from HubSpot instead of a sheet; state in a database so two runs at once cannot double-assign; alerts on the error branch to an on-call channel; and CI running the tests on every change (see `ci/`).
