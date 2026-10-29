"""Load routing rules and owner data. Everything you would tweak lives in config/ and data/."""
import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_rules(path=None):
    path = Path(path) if path else ROOT / "config" / "routing_rules.json"
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_owners(path):
    owners = []
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            row["ooo"] = row["ooo"].strip().lower() in ("true", "yes", "1")
            row["open_leads_today"] = int(row["open_leads_today"] or 0)
            row["daily_cap"] = int(row["daily_cap"] or 0)
            owners.append(row)
    return owners


def read_submissions(path):
    """n8n node: Form Webhook. Here the 'webhook body' is one CSV row per submission."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        return [dict(r) for r in csv.DictReader(f)]
