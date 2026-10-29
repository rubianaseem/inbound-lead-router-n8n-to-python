# Walk through it line by line

Open `lead_router/nodes.py` and `lead_router/workflow.py` next to this page. Each section below is one n8n node, in the order a lead travels.

## 1. Normalise Fields (n8n Set node)

```python
email = (raw.get("Email") or "").strip().lower()
```

- `raw.get("Email")` reads the form field. `or ""` turns a missing value into an empty string so the next calls never crash on `None`.
- `.strip()` removes stray spaces (row 2 in the sample has a trailing space). `.lower()` makes `PRIYA.SHAH@Northwind-Logistics.com` and `priya.shah@northwind-logistics.com` the same email. Without this, dedupe misses it.

```python
"domain": email.split("@", 1)[1] if "@" in email else "",
"country": normalise_country(country_raw, rules),
```

- The domain drives three later steps: the free-mail check, the company owner lookup and enrichment.
- `normalise_country` checks the alias list first, so "UK" becomes "GB" and "Deutschland" becomes "DE". It only trusts a bare two-letter value after that. I hit this bug while building: "UK" was passing as a country code and the lead fell out of EMEA routing.

## 2. Validate and Flag Junk (n8n Code node)

```python
hits = [t for t in rules["junk_tokens"] if re.search(rf"\b{re.escape(t)}\b", text)]
```

- A list comprehension: for each junk word ("test", "asdf"), keep it if it appears as a whole word. `\b` is a word boundary, so "Testa" or "contest" does not match.
- The function returns a list of reasons, not True/False. The junk file then says why each row was dropped, which is the first question anyone asks.

## 3. Dedupe In Batch (n8n Remove Duplicates)

```python
first = seen.get(lead["email"])
if first is None:
    seen[lead["email"]] = lead
    kept.append(lead)
else:
    first["also_submitted"].append(lead["form_id"])
```

- `seen` is a dictionary from email to the first lead with that email.
- A later submission is not thrown away: its form name is added to `also_submitted`, and any field the first one left blank (phone, country) is filled in. The rep sees "also submitted content_download" in the Slack alert.

## 4. Retries (n8n Retry On Fail setting)

```python
for attempt in range(1, attempts + 1):
    try:
        return fn(*args)
    except TransientError as exc:
        if attempt == attempts:
            raise
        delay = base_delay * (2 ** (attempt - 1))
        sleep(delay)
```

- Try the call. If it fails with a temporary error (timeout, 429, 5xx), wait 1s, then 2s, then give up.
- Only `TransientError` is retried. A 401 (bad token) fails at once, because retrying will not fix it.
- `sleep` is passed in, so tests and mock runs skip the waiting. The sample domain `brightpath.co.uk` fails twice on purpose so you can watch this happen in the log.
- In `workflow.py`, a final failure is caught and the lead continues without enrichment. That is n8n's "Continue On Fail".

## 5. Score Lead (n8n Code node)

```python
parts["form"] = s["form"].get(lead["form_id"], 0)
parts["employees"] = next((pts for floor, pts in s["employees"] if lead.get("employees", 0) >= floor), 0)
total = max(0, min(100, sum(parts.values())))
```

- Every rule writes into `parts`, so you can see how a score was built (it is saved in `run_log.jsonl`).
- The employees line walks the bands `[[1000, 25], [200, 18], ...]` from largest to smallest and takes the first one the company clears.
- `max(0, min(100, ...))` keeps the score between 0 and 100. Tier A is 70 and up, B is 45 and up.

## 6. Assign Owner (n8n Code node)

```python
if existing:
    if available(existing):
        return existing, f"kept {lead['ownership_source']}", rr_pointer
```

- Rule 1: whoever already owns the contact, or the account at that domain, keeps the lead if they are in and under their cap. This is what stops two reps working one account.

```python
for step in range(n):
    idx = (rr_pointer + step) % n
    cand = members[idx]
    if available(cand):
        return cand, skipped_note + f"round robin in {pool}", (idx + 1) % n
```

- Rule 2: round robin. `rr_pointer` remembers whose turn it is. `% n` wraps back to the first rep after the last one.
- If it is Owen's turn but Owen is OOO, the loop moves to the next rep. The new pointer is the rep after the one who got the lead, so turns stay fair.
- Rule 3: if the loop finishes without a match, the function returns `None` and a reason naming each rep and why they were skipped. The lead goes to the RevOps queue.

## 7. The workflow loop and the error branch

```python
for lead in kept:
    node = "Search HubSpot Contact"
    try:
        ...
        state.mark(lead["key"])
    except Exception as exc:
        slack.post(nodes.slack_error_alert(node, lead["email"], exc))
```

- `node` is updated before every step, so when something fails the alert names the exact node. This is n8n's Error Trigger plus "last node executed".
- The `try` is inside the loop, so one bad lead does not stop the other seven.
- `state.mark` only runs on success. A failed lead is not marked, so the next run tries it again, and leads that worked are skipped (the idempotency key is a hash of email, form and timestamp).

## Try it

1. Set Lena Fischer to `ooo` = `true` in `data/sample_owners.csv` and rerun with `--reset-state`. Watch Sofia move to Sam.
2. Change the tier A threshold in `config/routing_rules.json` to 85 and see who drops to B.
3. Run `pytest -q -k ooo` to run only the OOO test.
