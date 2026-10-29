"""The n8n workflow, as one Python function you can read top to bottom.

run_batch() walks every submission through the same nodes, in the same order,
as workflows/inbound-lead-routing.n8n.json. NODE_MAP says which Python function
stands in for which n8n node; tests check that no node is left unmapped.
"""
import logging
from datetime import datetime, timezone

from . import nodes
from .adapters import TransientError, with_retries
from .rationale import make_rationale

log = logging.getLogger("lead_router")

NODE_MAP = {
    "Form Webhook": "config.read_submissions",
    "Normalise Fields": "nodes.normalise",
    "Validate and Flag Junk": "nodes.flag_junk",
    "Is Junk?": "workflow.run_batch (if junk_reasons)",
    "Append Junk to Sheet": "workflow.run_batch -> out/junk_and_duplicates.csv",
    "Dedupe In Batch": "nodes.dedupe_in_batch",
    "Search HubSpot Contact": "adapters.MockCRM / HubSpotCRM.search_contact",
    "Search HubSpot Company by Domain": "adapters.MockCRM / HubSpotCRM.company_owner",
    "Merge CRM Context": "nodes.merge_crm_context",
    "Enrich Company": "adapters.MockEnrichment.lookup + adapters.with_retries + nodes.apply_enrichment",
    "Score Lead": "nodes.score_lead",
    "Route by Tier": "workflow.run_batch (if tier == 'C')",
    "Add to Nurture List": "workflow.run_batch -> nurture upsert",
    "Resolve Territory": "nodes.resolve_territory",
    "Get Owner Availability": "config.load_owners",
    "Assign Owner": "nodes.assign_owner",
    "Has Owner?": "workflow.run_batch (if owner)",
    "Upsert HubSpot Contact": "nodes.build_upsert -> out/hubspot_upserts.json",
    "Slack Alert Owner": "nodes.slack_owner_alert + rationale.make_rationale",
    "Slack RevOps Queue": "nodes.slack_queue_alert",
    "Respond to Webhook": "workflow.run_batch return value (summary)",
    "Error Trigger": "workflow.run_batch try/except per lead",
    "Slack Error Alert": "nodes.slack_error_alert",
}


def _event(events, lead_email, node, **detail):
    events.append({"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                   "lead": lead_email, "node": node, **detail})


def run_batch(raw_rows, rules, owners, crm, enricher, slack, state, sleep=None):
    events, decisions, upserts, junk, errors = [], [], [], [], []
    skipped = 0
    retry_kwargs = {"sleep": sleep} if sleep else {}

    # Form Webhook -> Normalise Fields, plus the idempotency check
    leads = []
    for raw in raw_rows:
        lead = nodes.normalise(raw, rules)
        lead["key"] = nodes.submission_key(lead)
        if state.seen(lead["key"]):
            skipped += 1
            _event(events, lead["email"], "Idempotency check", result="already processed, skipped")
            continue
        leads.append(lead)

    # Validate and Flag Junk -> Is Junk? -> Append Junk to Sheet
    clean = []
    for lead in leads:
        reasons = nodes.flag_junk(lead, rules)
        if reasons:
            junk.append({**lead, "outcome": "junk", "detail": "; ".join(reasons)})
            state.mark(lead["key"])
            _event(events, lead["email"], "Is Junk?", result="junk", reasons=reasons)
        else:
            clean.append(lead)

    # Dedupe In Batch
    kept, dupes = nodes.dedupe_in_batch(clean)
    for d in dupes:
        junk.append({**d, "outcome": "duplicate", "detail": "merged into the earlier submission"})
        state.mark(d["key"])
        _event(events, d["email"], "Dedupe In Batch", result="duplicate merged")

    for lead in kept:
        node = "Search HubSpot Contact"
        try:
            contact = crm.search_contact(lead["email"])
            node = "Search HubSpot Company by Domain"
            company_owner = "" if lead["domain"] in rules["free_mail_domains"] else crm.company_owner(lead["domain"])
            node = "Merge CRM Context"
            nodes.merge_crm_context(lead, contact, company_owner)
            _event(events, lead["email"], node, crm_action=lead["crm_action"],
                   existing_owner=lead["existing_owner_id"] or None)

            node = "Enrich Company"
            enrichment, enrich_status = None, "skipped (free mail)"
            if lead["domain"] not in rules["free_mail_domains"]:
                try:
                    enrichment = with_retries(enricher.lookup, lead["domain"], label=f"enrich {lead['domain']}", **retry_kwargs)
                    enrich_status = "ok" if enrichment else "no match"
                except TransientError as exc:
                    enrich_status = f"failed after retries ({exc}); continued without it"
            nodes.apply_enrichment(lead, enrichment)
            lead["enrichment_status"] = enrich_status
            _event(events, lead["email"], node, status=enrich_status)

            node = "Score Lead"
            nodes.score_lead(lead, rules)
            _event(events, lead["email"], node, score=lead["score"], tier=lead["tier"], parts=lead["score_parts"])

            node = "Route by Tier"
            owner, reason, pool = None, "", ""
            if lead["tier"] == "C":
                reason = "tier C: nurture list, no rep alert"
                outcome = "nurture"
            else:
                node = "Resolve Territory"
                pool = nodes.resolve_territory(lead, rules)
                node = "Assign Owner"
                owner, reason, new_ptr = nodes.assign_owner(lead, pool, owners, state.rr.get(pool, 0), rules)
                if pool:
                    state.rr[pool] = new_ptr
                if owner:
                    owner["open_leads_today"] += 1
                    outcome = "assigned"
                else:
                    outcome = "queued"
            _event(events, lead["email"], node, outcome=outcome, pool=pool or None,
                   owner=owner["name"] if owner else None, reason=reason)

            lead["outcome"] = outcome
            node = "Upsert HubSpot Contact"
            upserts.append(nodes.build_upsert(lead, owner))

            rationale, rationale_source = "", ""
            if outcome == "assigned":
                node = "Slack Alert Owner"
                rationale, rationale_source = make_rationale(lead, reason)
                slack.post(nodes.slack_owner_alert(lead, owner, rationale))
            elif outcome == "queued":
                node = "Slack RevOps Queue"
                slack.post(nodes.slack_queue_alert(lead, reason, rules["fallback_queue"]))

            decisions.append({
                "email": lead["email"], "name": f"{lead['firstname']} {lead['lastname']}",
                "company": lead["company"], "country": lead["country"] or "", "employees": lead["employees"],
                "score": lead["score"], "tier": lead["tier"], "outcome": outcome, "pool": pool,
                "owner": owner["name"] if owner else ("" if outcome == "nurture" else rules["fallback_queue"]),
                "crm_action": lead["crm_action"], "reason": reason,
                "enrichment": lead["enrichment_status"], "rationale_source": rationale_source,
            })
            state.mark(lead["key"])
        except Exception as exc:  # Error Trigger -> Slack Error Alert
            log.error("node %s failed for %s: %s", node, lead["email"], exc)
            slack.post(nodes.slack_error_alert(node, lead["email"], exc))
            errors.append({"email": lead["email"], "node": node, "error": f"{type(exc).__name__}: {exc}"})
            _event(events, lead["email"], "Error Trigger", failed_node=node, error=str(exc))
            # not marked processed, so the next run retries this lead

    # Respond to Webhook
    summary = {
        "received": len(raw_rows),
        "skipped_already_processed": skipped,
        "junk": sum(1 for j in junk if j["outcome"] == "junk"),
        "duplicates": sum(1 for j in junk if j["outcome"] == "duplicate"),
        "assigned": sum(1 for d in decisions if d["outcome"] == "assigned"),
        "queued": sum(1 for d in decisions if d["outcome"] == "queued"),
        "nurture": sum(1 for d in decisions if d["outcome"] == "nurture"),
        "errors": len(errors),
    }
    return {"summary": summary, "decisions": decisions, "upserts": upserts, "junk": junk,
            "errors": errors, "events": events, "slack": slack.messages}
