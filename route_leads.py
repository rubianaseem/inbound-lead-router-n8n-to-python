"""Run the inbound lead router on a CSV of form submissions.

    python route_leads.py                     # sample data, all mocks, no keys needed
    python route_leads.py --reset-state       # forget earlier runs and route everything again
    python route_leads.py --node-map          # show which Python function replaces each n8n node
"""
import argparse
import csv
import json
import logging
import os
import sys
from pathlib import Path

from lead_router.adapters import HubSpotCRM, MockCRM, MockEnrichment, SlackOutbox
from lead_router.config import ROOT, load_owners, load_rules, read_submissions
from lead_router.state import RunState
from lead_router.workflow import NODE_MAP, run_batch

DEFAULT_WORKFLOW = ROOT / "workflows" / "inbound-lead-routing.n8n.json"


def print_node_map(workflow_path):
    wf = json.loads(Path(workflow_path).read_text(encoding="utf-8"))
    missing = 0
    print(f"{'n8n node':36} {'type':28} Python")
    for n in wf["nodes"]:
        target = NODE_MAP.get(n["name"])
        missing += target is None
        print(f"{n['name']:36} {n['type'].split('.')[-1]:28} {target or 'NOT MAPPED'}")
    print(f"\n{len(wf['nodes'])} nodes, {missing} unmapped")
    return 1 if missing else 0


def write_csv(path, rows, fields):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--input", default=str(ROOT / "data" / "sample_form_submissions.csv"))
    p.add_argument("--crm", default=str(ROOT / "data" / "sample_crm_contacts.csv"), help="mock CRM CSV (ignored if HUBSPOT_TOKEN is set)")
    p.add_argument("--owners", default=str(ROOT / "data" / "sample_owners.csv"))
    p.add_argument("--enrichment", default=str(ROOT / "data" / "sample_enrichment.json"))
    p.add_argument("--rules", default=str(ROOT / "config" / "routing_rules.json"))
    p.add_argument("--out", default=str(ROOT / "out"))
    p.add_argument("--state", default=None, help="state file (default: <out>/state.json)")
    p.add_argument("--reset-state", action="store_true")
    p.add_argument("--send-slack", action="store_true", help="really post to SLACK_WEBHOOK_URL")
    p.add_argument("--node-map", action="store_true")
    p.add_argument("--workflow", default=str(DEFAULT_WORKFLOW))
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if args.node_map:
        return print_node_map(args.workflow)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    state_path = Path(args.state) if args.state else out / "state.json"
    if args.reset_state and state_path.exists():
        state_path.unlink()

    token = os.environ.get("HUBSPOT_TOKEN")
    crm = HubSpotCRM(token) if token else MockCRM(args.crm)
    state = RunState(state_path)
    result = run_batch(
        read_submissions(args.input), load_rules(args.rules), load_owners(args.owners),
        crm, MockEnrichment(args.enrichment), SlackOutbox(send=args.send_slack), state,
        # mocks never need real waiting between retries; live APIs do
        sleep=None if token else (lambda seconds: None),
    )
    state.save()
    return finish(result, out, args, crm)


def finish(result, out, args, crm):
    write_csv(out / "routing_decisions.csv", result["decisions"],
              ["email", "name", "company", "country", "employees", "score", "tier", "outcome", "pool",
               "owner", "crm_action", "reason", "enrichment", "rationale_source"])
    write_csv(out / "junk_and_duplicates.csv", result["junk"],
              ["email", "firstname", "lastname", "company", "form_id", "outcome", "detail"])
    write_csv(out / "errors.csv", result["errors"], ["email", "node", "error"])
    (out / "hubspot_upserts.json").write_text(json.dumps(result["upserts"], indent=2), encoding="utf-8")
    with open(out / "run_log.jsonl", "w", encoding="utf-8") as f:
        for e in result["events"]:
            f.write(json.dumps(e) + "\n")
    with open(out / "slack_messages.md", "w", encoding="utf-8") as f:
        f.write("# Slack messages (not sent unless --send-slack and SLACK_WEBHOOK_URL)\n\n")
        for m in result["slack"]:
            f.write(f"**{m['channel']}**\n\n{m['text']}\n\n---\n\n")

    s = result["summary"]
    mode = "HubSpot (read-only)" if isinstance(crm, HubSpotCRM) else "mock CRM"
    print(f"\nInbound lead router: {s['received']} submissions, {mode}")
    print(f"  assigned {s['assigned']} | queued {s['queued']} | nurture {s['nurture']} | "
          f"junk {s['junk']} | duplicates {s['duplicates']} | skipped {s['skipped_already_processed']} | errors {s['errors']}\n")
    for d in result["decisions"]:
        who = d["owner"] or "-"
        print(f"  {d['tier']} {d['score']:>3}  {d['email']:38} {d['outcome']:9} {who:22} {d['reason']}")
    for j in result["junk"]:
        print(f"  -   -  {j['email']:38} {j['outcome']:9} {'-':22} {j['detail']}")
    print(f"\nFiles in {out}/: routing_decisions.csv, hubspot_upserts.json, slack_messages.md, "
          "junk_and_duplicates.csv, errors.csv, run_log.jsonl")
    if s["skipped_already_processed"]:
        print(f"{s['skipped_already_processed']} submissions were already routed in an earlier run. Use --reset-state to route them again.")
    print("Nothing was written to your CRM. Review hubspot_upserts.json, then import or wire the upsert node.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
