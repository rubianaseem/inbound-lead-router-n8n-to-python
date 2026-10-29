"""The one optional AI step: a short 'why you got this lead' line for the rep.
No ANTHROPIC_API_KEY means a template line. The routing decision itself is
always rules-based, so it is the same with or without a key."""
import os

MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-5")


def template_rationale(lead, reason):
    bits = [reason]
    if lead.get("employees"):
        bits.append(f"{lead['employees']} employees")
    if lead.get("also_submitted"):
        bits.append("also submitted " + ", ".join(lead["also_submitted"]))
    if lead["message"]:
        bits.append(f'said: "{lead["message"][:90]}"')
    text = "; ".join(bits)
    return text if text.endswith(('"', ".")) else text + "."


def make_rationale(lead, reason):
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return template_rationale(lead, reason), "template"
    try:
        import anthropic

        client = anthropic.Anthropic(api_key=key)
        prompt = (
            "Write one plain sentence (max 35 words, no emojis, no hype) telling a sales rep why this "
            "inbound lead is worth a fast follow-up and what to open with. Use only these facts.\n"
            f"Routing reason: {reason}\nTitle: {lead['jobtitle']}\nCompany: {lead['company']} "
            f"({lead.get('employees') or 'unknown'} employees, {lead.get('industry') or 'unknown industry'})\n"
            f"Form: {lead['form_id']}\nMessage: {lead['message']}\nScore: {lead['score']} ({lead['tier']})"
        )
        resp = client.messages.create(model=MODEL, max_tokens=120, messages=[{"role": "user", "content": prompt}])
        return resp.content[0].text.strip(), "claude"
    except Exception as exc:  # any API problem falls back to the template
        return template_rationale(lead, reason) + f" (Claude unavailable: {type(exc).__name__})", "template"
