> This project now lives in https://github.com/rubianaseem/gtm-engineering

# inbound-lead-router-n8n-to-python

A 23-node n8n inbound lead routing workflow, rebuilt node for node as a tested Python script: form intake, junk filter, dedupe, CRM match, enrichment, scoring, territory and round-robin assignment with OOO fallback, Slack alerts and an error branch.

Built by Rubia Naseem, GTM Engineer (12+ yrs CRM/RevOps, HubSpot & Salesforce).

## The pain point

Lead routing is usually the first n8n workflow that gets big. It starts as a webhook and a Slack message, then picks up dedupe, territories, OOO cover and retries, and one day nobody can say why a lead went to the wrong rep. That is when people start asking whether it should be code.

> "We're now migrating the important ones to plain Python scripts on Cloud Run, mostly because they're easier to debug, version control, and hand off to someone else."
> [r/n8n: We have ~50 n8n flows, undocumented, constantly breaking](https://www.reddit.com/r/n8n/comments/1tgrlhg/we_have_50_n8n_flows_undocumented_constantly/)

> "Debugging in n8n can be quite painful. The visual interface makes simple workflows easy to follow, but once things get more complicated, it’s difficult to pinpoint exactly where things are going wrong"
> [r/n8n: Why I Left n8n for Python](https://www.reddit.com/r/n8n/comments/1mcm9d2/why_i_left_n8n_for_python_and_why_it_was_the_best/)

I wanted to see both versions side by side, so I could judge when to keep a workflow in n8n and when to move it.

## What it does

- Ships the original n8n export (`workflows/inbound-lead-routing.n8n.json`, 23 nodes) and a Python rebuild where each node is one small function. `--node-map` prints the mapping and fails if a node is missing.
- Cleans form data (email case, country names like "UK" and "Deutschland"), flags test and junk entries, and merges duplicate submissions instead of silently dropping them.
- Matches each lead to an existing HubSpot contact or account owner, enriches the company (with retries), scores it and sorts it into A, B or C.
- Assigns an owner: the existing owner keeps the lead if available, otherwise round robin in the territory pool, skipping reps who are OOO or at their daily cap. If nobody is free, the lead goes to a RevOps queue with the reason spelled out.
- Drafts Slack alerts, HubSpot upsert payloads and a per-node run log. Re-running skips leads already routed, and one failing lead raises an error alert without stopping the batch.
- 12 pytest tests cover each node, the retry logic, idempotency and the error branch.

## Where each step runs

1. **GitHub** is where the code lives. You copy it to your computer once with `git clone`.
2. **Terminal** (Mac Terminal or the terminal inside Cursor) is where you run the script. It reads the CSV of form submissions and the rep roster from the `data/` folder.
3. **Claude is optional.** With no API key, the built-in rules do all the routing and write a template "why you" line for each rep. With `ANTHROPIC_API_KEY` set, Claude writes that line instead. The routing decision is always rules-based, and it still runs in the terminal.
4. **Your real tools come last.** The script writes files to `out/`: who got which lead and why, the HubSpot payloads, and the Slack messages. You review them, then import or switch on the live connections in SETUP.md.
5. **It never writes to your CRM.** With a HubSpot token it only reads (contact and company lookups). Slack posts happen only if you pass `--send-slack`.

## Quick start

```bash
git clone https://github.com/rubianaseem/inbound-lead-router-n8n-to-python.git
cd inbound-lead-router-n8n-to-python
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python route_leads.py --reset-state
python route_leads.py --node-map
pytest -q
```

## Example

```
Inbound lead router: 8 submissions, mock CRM
  assigned 4 | queued 1 | nurture 1 | junk 1 | duplicates 1 | skipped 0 | errors 0

  A  89  priya.shah@northwind-logistics.com  assigned  Ava Collins           kept account owner (domain match)
  C   0  tom.becker77@gmail.com              nurture   -                     tier C: nurture list, no rep alert
  A  81  sofia.marin@helio-analytics.de      assigned  Lena Fischer          contact owner Owen Hughes is OOO; round robin in EMEA
  B  62  james.oneill@brightpath.co.uk       assigned  Sam Okafor            round robin in EMEA
  A  85  mei.tan@kirin-cloud.sg              queued    RevOps routing queue  everyone in APAC unavailable: Kenji Sato (full), Aditi Rao (OOO)
  B  68  carlos@ruiz-studio.mx               assigned  Hannah Price          round robin in NA
  -   -  test@test.com                       junk      -                     junk domain test.com; junk tokens: test, asdf; placeholder phone
  -   -  priya.shah@northwind-logistics.com  duplicate -                     merged into the earlier submission
```

## More

- [SETUP.md](SETUP.md): install, API keys, connecting real HubSpot, Slack and n8n, extending it, troubleshooting
- [docs/DETAILS.md](docs/DETAILS.md): node map, when to keep it in n8n vs move to Python, cost, stack swaps, what production would add
- [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md): walk through the key code line by line
