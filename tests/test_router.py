import json

import pytest

from lead_router import nodes
from lead_router.adapters import MockCRM, MockEnrichment, SlackOutbox, TransientError, with_retries
from lead_router.config import ROOT, load_owners, load_rules, read_submissions
from lead_router.state import RunState
from lead_router.workflow import NODE_MAP, run_batch

DATA = ROOT / "data"


@pytest.fixture
def rules():
    return load_rules()


@pytest.fixture
def owners():
    return load_owners(DATA / "sample_owners.csv")


def run(tmp_path, crm=None, rows=None):
    return run_batch(
        rows or read_submissions(DATA / "sample_form_submissions.csv"), load_rules(),
        load_owners(DATA / "sample_owners.csv"), crm or MockCRM(DATA / "sample_crm_contacts.csv"),
        MockEnrichment(DATA / "sample_enrichment.json"), SlackOutbox(), RunState(tmp_path / "state.json"),
        sleep=lambda s: None,
    )


def lead(rules, **over):
    raw = {"Email": "a.b@acme.io", "First Name": "a", "Last Name": "b", "Job Title": "Director of Sales",
           "Company": "Acme", "Country": "US", "form_id": "demo_request", "submitted_at": "t1"}
    raw.update(over)
    return nodes.normalise(raw, rules)


def test_normalise_cleans_case_and_country(rules):
    l = lead(rules, Email=" PRIYA@Acme.IO ", Country="UK")
    assert l["email"] == "priya@acme.io" and l["domain"] == "acme.io"
    assert l["country"] == "GB"  # alias wins over the 2-letter shortcut
    assert nodes.normalise_country("Deutschland", rules) == "DE"
    assert nodes.normalise_country("Atlantis", rules) == ""


def test_junk_flags_test_entries_but_not_real_leads(rules):
    junk = lead(rules, Email="test@test.com", **{"First Name": "Test", "Company": "asdf"})
    assert nodes.flag_junk(junk, rules)
    assert nodes.flag_junk(lead(rules), rules) == []


def test_dedupe_keeps_first_and_fills_gaps(rules):
    first = lead(rules, Email="x@acme.io", Phone="")
    second = lead(rules, Email="X@ACME.io", Phone="+1 555", form_id="content_download", submitted_at="t2")
    kept, dupes = nodes.dedupe_in_batch([first, second])
    assert len(kept) == 1 and len(dupes) == 1
    assert kept[0]["phone"] == "+1555" and kept[0]["also_submitted"] == ["content_download"]


def test_free_mail_is_penalised(rules):
    a = nodes.score_lead({**lead(rules), "employees": 0}, rules)["score"]
    b = nodes.score_lead({**lead(rules, Email="a.b@gmail.com"), "employees": 0}, rules)["score"]
    assert a - b == 15


def test_existing_owner_kept_when_available(rules, owners):
    l = {**lead(rules), "existing_owner_id": "o-na-2", "ownership_source": "contact owner"}
    owner, reason, _ = nodes.assign_owner(l, "NA", owners, 0, rules)
    assert owner["owner_id"] == "o-na-2" and "kept" in reason


def test_ooo_owner_falls_back_to_round_robin(rules, owners):
    l = {**lead(rules), "existing_owner_id": "o-emea-1", "ownership_source": "contact owner"}
    owner, reason, ptr = nodes.assign_owner(l, "EMEA", owners, 0, rules)
    assert owner["owner_id"] == "o-emea-2" and "OOO" in reason and ptr == 2


def test_round_robin_rotates_and_skips_full_reps(rules, owners):
    l = {**lead(rules), "existing_owner_id": ""}
    first, _, ptr = nodes.assign_owner(l, "NA", owners, 0, rules)
    second, _, _ = nodes.assign_owner(l, "NA", owners, ptr, rules)
    assert first["owner_id"] != second["owner_id"]
    none, reason, _ = nodes.assign_owner(l, "APAC", owners, 0, rules)
    assert none is None and "unavailable" in reason


def test_retries_then_succeeds_and_then_gives_up():
    calls = {"n": 0}

    def flaky(_):
        calls["n"] += 1
        if calls["n"] < 3:
            raise TransientError("timeout")
        return "ok"

    assert with_retries(flaky, "x", sleep=lambda s: None) == "ok"
    with pytest.raises(TransientError):
        with_retries(lambda _: (_ for _ in ()).throw(TransientError("down")), "x", sleep=lambda s: None)


def test_sample_run_end_to_end(tmp_path):
    r = run(tmp_path)
    s = r["summary"]
    assert (s["assigned"], s["queued"], s["nurture"], s["junk"], s["duplicates"], s["errors"]) == (4, 1, 1, 1, 1, 0)
    by_email = {d["email"]: d for d in r["decisions"]}
    assert by_email["priya.shah@northwind-logistics.com"]["owner"] == "Ava Collins"
    assert by_email["carlos@ruiz-studio.mx"]["country"] == "MX"  # filled from enrichment
    assert by_email["james.oneill@brightpath.co.uk"]["enrichment"] == "ok"  # after 2 simulated timeouts


def test_second_run_is_idempotent(tmp_path):
    rows = read_submissions(DATA / "sample_form_submissions.csv")

    def once():
        st = RunState(tmp_path / "state.json")
        r = run_batch(rows, load_rules(), load_owners(DATA / "sample_owners.csv"),
                      MockCRM(DATA / "sample_crm_contacts.csv"), MockEnrichment(DATA / "sample_enrichment.json"),
                      SlackOutbox(), st, sleep=lambda s: None)
        st.save()
        return r

    first, second = once(), once()
    assert first["summary"]["assigned"] == 4
    assert second["summary"]["skipped_already_processed"] == 8
    assert not second["slack"] and not second["upserts"]  # no double alerts, no double writes


class BrokenCRM(MockCRM):
    def search_contact(self, email):
        if email.startswith("mei"):
            raise RuntimeError("HubSpot 401: token expired")
        return super().search_contact(email)


def test_error_branch_alerts_and_leaves_lead_for_retry(tmp_path):
    st = RunState(tmp_path / "s.json")
    r = run_batch(read_submissions(DATA / "sample_form_submissions.csv"), load_rules(),
                  load_owners(DATA / "sample_owners.csv"), BrokenCRM(DATA / "sample_crm_contacts.csv"),
                  MockEnrichment(DATA / "sample_enrichment.json"), SlackOutbox(), st, sleep=lambda s: None)
    assert r["errors"][0]["node"] == "Search HubSpot Contact"
    assert any(m["channel"] == "#revops-alerts" for m in r["slack"])
    mei_keys = [nodes.submission_key(nodes.normalise(x, load_rules())) for x in
                read_submissions(DATA / "sample_form_submissions.csv") if x["Email"].startswith("mei")]
    assert not st.seen(mei_keys[0])
    assert r["summary"]["assigned"] == 4  # one bad lead does not stop the batch


def test_every_n8n_node_has_a_python_equivalent():
    wf = json.loads((ROOT / "workflows" / "inbound-lead-routing.n8n.json").read_text())
    names = {n["name"] for n in wf["nodes"]}
    assert names == set(NODE_MAP)
    for src, conns in wf["connections"].items():
        assert src in names
        for branch in conns["main"]:
            for target in branch:
                assert target["node"] in names
