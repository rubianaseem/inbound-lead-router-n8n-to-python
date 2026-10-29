"""Outside systems: CRM lookups, enrichment, Slack.

Each has a mock (default, reads local files) and a real version you switch on
with environment variables. The workflow code never knows which one it has.
"""
import csv
import json
import logging
import os
import time
import urllib.error
import urllib.request

log = logging.getLogger("lead_router")


class TransientError(Exception):
    """A failure worth retrying (timeout, 429, 5xx)."""


def with_retries(fn, *args, attempts=3, base_delay=1.0, sleep=time.sleep, label="call"):
    """n8n's 'Retry On Fail' setting, written out: try, wait, try again."""
    for attempt in range(1, attempts + 1):
        try:
            return fn(*args)
        except TransientError as exc:
            if attempt == attempts:
                raise
            delay = base_delay * (2 ** (attempt - 1))
            log.warning("%s failed (%s), retry %d/%d in %.1fs", label, exc, attempt, attempts - 1, delay)
            sleep(delay)


# ---- CRM --------------------------------------------------------------------
class MockCRM:
    def __init__(self, contacts_csv):
        with open(contacts_csv, newline="", encoding="utf-8") as f:
            self.rows = list(csv.DictReader(f))

    def search_contact(self, email):
        return next((r for r in self.rows if r["email"].strip().lower() == email), None)

    def company_owner(self, domain):
        """Owner of any existing contact at the same domain (a stand-in for the company record)."""
        for r in self.rows:
            if r["company_domain"].lower() == domain and r.get("owner_id"):
                return r["owner_id"]
        return ""


class HubSpotCRM:
    """Read-only HubSpot lookups via the CRM search API. Needs HUBSPOT_TOKEN
    (a private app token with crm.objects.contacts.read and companies.read)."""

    BASE = "https://api.hubapi.com"

    def __init__(self, token):
        self.token = token

    def _search(self, obj, prop, value, props):
        body = {
            "filterGroups": [{"filters": [{"propertyName": prop, "operator": "EQ", "value": value}]}],
            "properties": props,
            "limit": 1,
        }
        req = urllib.request.Request(
            f"{self.BASE}/crm/v3/objects/{obj}/search",
            data=json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                results = json.load(resp).get("results", [])
        except urllib.error.HTTPError as exc:
            if exc.code == 429 or exc.code >= 500:
                raise TransientError(f"HubSpot {exc.code}") from exc
            raise
        except (urllib.error.URLError, TimeoutError) as exc:
            raise TransientError(str(exc)) from exc
        return results[0] if results else None

    def search_contact(self, email):
        hit = with_retries(self._search, "contacts", "email", email, ["email", "hubspot_owner_id"], label="HubSpot contact search")
        if not hit:
            return None
        return {"contact_id": hit["id"], "email": email, "owner_id": hit["properties"].get("hubspot_owner_id") or ""}

    def company_owner(self, domain):
        hit = with_retries(self._search, "companies", "domain", domain, ["domain", "hubspot_owner_id"], label="HubSpot company search")
        return (hit or {}).get("properties", {}).get("hubspot_owner_id") or ""


# ---- Enrichment -------------------------------------------------------------
class MockEnrichment:
    """Reads data/sample_enrichment.json. A domain with "_flaky": N fails N times
    with a timeout first, so you can watch the retry logic work."""

    def __init__(self, path):
        with open(path, encoding="utf-8") as f:
            self.data = json.load(f)
        self.calls = {}

    def lookup(self, domain):
        self.calls[domain] = self.calls.get(domain, 0) + 1
        rec = self.data.get(domain)
        if rec and self.calls[domain] <= rec.get("_flaky", 0):
            raise TransientError("enrichment timeout (simulated)")
        return {k: v for k, v in rec.items() if not k.startswith("_")} if rec else None


# ---- Slack ------------------------------------------------------------------
class SlackOutbox:
    """Collects messages. Posts them only if send=True and SLACK_WEBHOOK_URL is set."""

    def __init__(self, send=False):
        self.messages = []
        self.webhook = os.environ.get("SLACK_WEBHOOK_URL", "") if send else ""

    def post(self, message):
        self.messages.append(message)
        if not self.webhook:
            return
        req = urllib.request.Request(
            self.webhook,
            data=json.dumps({"text": f"[{message['channel']}] {message['text']}"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        urllib.request.urlopen(req, timeout=10).read()
