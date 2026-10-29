"""One function per n8n node. Each takes plain dicts and returns plain dicts,
so every step can be unit tested without a running n8n instance or any API.
"""
import hashlib
import re

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$")

SENIORITY_PATTERNS = [
    ("c_level", r"\b(ceo|cto|cfo|coo|cmo|cro|chief|founder|co-founder|owner|president)\b"),
    ("vp", r"\b(vp|vice president|svp|evp)\b"),
    ("head", r"\bhead of\b"),
    ("director", r"\bdirector\b"),
    ("manager", r"\b(manager|lead)\b"),
]


# ---- n8n: Normalise Fields (Set node) ---------------------------------------
def normalise(raw, rules):
    """Rename form fields to CRM-style names and clean the values."""
    email = (raw.get("Email") or "").strip().lower()
    country_raw = (raw.get("Country") or "").strip()
    return {
        "submitted_at": (raw.get("submitted_at") or "").strip(),
        "form_id": (raw.get("form_id") or "").strip(),
        "firstname": (raw.get("First Name") or "").strip().title(),
        "lastname": (raw.get("Last Name") or "").strip().title(),
        "email": email,
        "domain": email.split("@", 1)[1] if "@" in email else "",
        "jobtitle": (raw.get("Job Title") or "").strip(),
        "company": (raw.get("Company") or "").strip(),
        "country": normalise_country(country_raw, rules),
        "country_raw": country_raw,
        "phone": re.sub(r"[^\d+]", "", raw.get("Phone") or ""),
        "message": (raw.get("Message") or "").strip(),
        "utm_source": (raw.get("utm_source") or "").strip().lower(),
    }


def normalise_country(value, rules):
    v = value.strip().lower()
    if not v:
        return ""
    if v in rules["country_aliases"]:  # aliases first: "UK" must become "GB"
        return rules["country_aliases"][v]
    if len(v) == 2 and v.isalpha():
        return v.upper()
    return ""


def submission_key(lead):
    """Idempotency key: same person + same form + same timestamp = same event."""
    raw = f"{lead['email']}|{lead['form_id']}|{lead['submitted_at']}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


# ---- n8n: Validate and Flag Junk (Code node) --------------------------------
def flag_junk(lead, rules):
    """Return a list of junk reasons. Empty list means the lead is real."""
    reasons = []
    if not EMAIL_RE.match(lead["email"]):
        reasons.append("invalid email")
    if lead["domain"] in rules["junk_domains"]:
        reasons.append(f"junk domain {lead['domain']}")
    text = " ".join([lead["firstname"], lead["lastname"], lead["company"], lead["jobtitle"]]).lower()
    hits = [t for t in rules["junk_tokens"] if re.search(rf"\b{re.escape(t)}\b", text)]
    if hits:
        reasons.append("junk tokens: " + ", ".join(hits))
    if lead["phone"] and set(lead["phone"].lstrip("+")) <= {"0"}:
        reasons.append("placeholder phone")
    return reasons


# ---- n8n: Dedupe In Batch (Remove Duplicates node) --------------------------
def dedupe_in_batch(leads):
    """Keep the first submission per email; fold later ones into it.
    n8n's Remove Duplicates drops the later rows silently. Here we keep a record."""
    kept, dupes, seen = [], [], {}
    for lead in leads:
        first = seen.get(lead["email"])
        if first is None:
            lead["also_submitted"] = []
            seen[lead["email"]] = lead
            kept.append(lead)
        else:
            first["also_submitted"].append(lead["form_id"])
            # fill gaps on the first record from the later one
            for field in ("phone", "company", "jobtitle", "country", "message"):
                if not first[field] and lead[field]:
                    first[field] = lead[field]
            dupes.append({**lead, "duplicate_of": first["email"]})
    return kept, dupes


# ---- n8n: Merge CRM Context (Merge node) ------------------------------------
def merge_crm_context(lead, contact, company_owner_id):
    """Combine the two HubSpot lookups into one decision about ownership."""
    lead["crm_contact_id"] = contact["contact_id"] if contact else ""
    lead["crm_action"] = "update" if contact else "create"
    if contact and contact.get("owner_id"):
        lead["existing_owner_id"] = contact["owner_id"]
        lead["ownership_source"] = "contact owner"
    elif company_owner_id:
        lead["existing_owner_id"] = company_owner_id
        lead["ownership_source"] = "account owner (domain match)"
    else:
        lead["existing_owner_id"] = ""
        lead["ownership_source"] = ""
    return lead


# ---- n8n: Enrich Company (HTTP Request with Retry On Fail + Continue On Fail)
def apply_enrichment(lead, enrichment):
    lead["employees"] = int(enrichment.get("employees") or 0) if enrichment else 0
    lead["industry"] = enrichment.get("industry", "") if enrichment else ""
    if enrichment and enrichment.get("company"):
        lead["company"] = lead["company"] or enrichment["company"]
    if not lead["country"] and enrichment and enrichment.get("country"):
        lead["country"] = enrichment["country"]
        lead["country_source"] = "enrichment"
    else:
        lead["country_source"] = "form" if lead["country"] else "missing"
    return lead


# ---- n8n: Score Lead (Code node) --------------------------------------------
def seniority(title):
    t = (title or "").lower()
    for level, pattern in SENIORITY_PATTERNS:
        if re.search(pattern, t):
            return level
    return "other"


def score_lead(lead, rules):
    s = rules["scoring"]
    parts = {}
    parts["form"] = s["form"].get(lead["form_id"], 0)
    parts["seniority"] = s["seniority"][seniority(lead["jobtitle"])]
    parts["employees"] = next((pts for floor, pts in s["employees"] if lead.get("employees", 0) >= floor), 0)
    msg = lead["message"].lower()
    parts["intent"] = min(sum(v for k, v in s["intent_keywords"].items() if k in msg), s["intent_cap"])
    if lead["domain"] in rules["free_mail_domains"]:
        parts["free_mail"] = s["free_mail_penalty"]
    if not lead["country"]:
        parts["missing_country"] = s["missing_country_penalty"]
    total = max(0, min(100, sum(parts.values())))
    tier = "A" if total >= s["tiers"]["A"] else "B" if total >= s["tiers"]["B"] else "C"
    lead["score"], lead["tier"], lead["score_parts"] = total, tier, parts
    return lead


# ---- n8n: Resolve Territory (Code node) -------------------------------------
def resolve_territory(lead, rules):
    if lead.get("employees", 0) >= rules["enterprise_employee_threshold"]:
        return rules["enterprise_pool"]
    for region, countries in rules["regions"].items():
        if lead["country"] in countries:
            return region
    return ""


# ---- n8n: Assign Owner (Code node: round robin + OOO/capacity fallback) -----
def available(owner):
    return not owner["ooo"] and owner["open_leads_today"] < owner["daily_cap"]


def assign_owner(lead, pool, owners, rr_pointer, rules):
    """Return (owner_or_None, reason, new_pointer).

    Order of precedence, the same as the n8n Code node:
    1. An existing contact/account owner keeps the lead if they are available.
    2. Otherwise round robin inside the territory pool, skipping OOO or full reps.
    3. Otherwise the RevOps fallback queue, with the reason spelled out.
    """
    by_id = {o["owner_id"]: o for o in owners}
    existing = by_id.get(lead.get("existing_owner_id", ""))
    if existing:
        if available(existing):
            return existing, f"kept {lead['ownership_source']}", rr_pointer
        why = "OOO" if existing["ooo"] else "at daily cap"
        skipped_note = f"{lead['ownership_source']} {existing['name']} is {why}; "
    else:
        skipped_note = ""

    if not pool:
        return None, skipped_note + "no territory (country unknown)", rr_pointer
    members = [o for o in owners if o["pool"] == pool]
    if not members:
        return None, skipped_note + f"no reps in pool {pool}", rr_pointer
    n = len(members)
    for step in range(n):
        idx = (rr_pointer + step) % n
        cand = members[idx]
        if available(cand):
            return cand, skipped_note + f"round robin in {pool}", (idx + 1) % n
    skipped = ", ".join(f"{o['name']} ({'OOO' if o['ooo'] else 'full'})" for o in members)
    return None, skipped_note + f"everyone in {pool} unavailable: {skipped}", rr_pointer


# ---- n8n: Upsert HubSpot Contact (HTTP Request) -----------------------------
def build_upsert(lead, owner):
    """The exact JSON body n8n would PATCH/POST to HubSpot. We write it to a file
    for review instead of sending it."""
    props = {
        "email": lead["email"],
        "firstname": lead["firstname"],
        "lastname": lead["lastname"],
        "jobtitle": lead["jobtitle"],
        "company": lead["company"],
        "country": lead["country"],
        "phone": lead["phone"],
        "lead_score_inbound": lead["score"],
        "lead_tier_inbound": lead["tier"],
        "inbound_route": lead.get("outcome", ""),
    }
    if lead["tier"] in ("A", "B"):
        props["hs_lead_status"] = "NEW"
    if owner:
        props["hubspot_owner_id"] = owner["owner_id"]
    return {
        "action": lead["crm_action"],
        "contact_id": lead["crm_contact_id"] or None,
        "idProperty": "email",
        "properties": {k: v for k, v in props.items() if v not in ("", None)},
    }


# ---- n8n: Slack nodes -------------------------------------------------------
def slack_owner_alert(lead, owner, rationale):
    return {
        "channel": f"@{owner['slack_id']}",
        "text": (
            f"New {lead['tier']}-tier inbound lead for {owner['name']}: "
            f"{lead['firstname']} {lead['lastname']}, {lead['jobtitle']} at {lead['company']} "
            f"({lead['country'] or 'country unknown'}). Score {lead['score']}. Form: {lead['form_id']}.\n"
            f"Why you: {rationale}"
        ),
    }


def slack_queue_alert(lead, reason, queue):
    return {
        "channel": "#revops-routing",
        "text": (
            f"Unassigned {lead['tier']}-tier lead in {queue}: {lead['firstname']} {lead['lastname']} "
            f"<{lead['email']}>, {lead['company'] or 'no company'}. Score {lead['score']}. Reason: {reason}."
        ),
    }


def slack_error_alert(node, item, error):
    return {
        "channel": "#revops-alerts",
        "text": f"Lead router failed at node '{node}' for {item}: {error}",
    }
