"""Tests for graph_vs_fhir.py: both storage models must give identical answers."""
from __future__ import annotations

import pytest

import graph_vs_fhir as gvf
from demo_graph_store import DemoGraphStore


DEMO_MODULES = ("neo4j_config", "neo4j_ops", "neo4j_connect", "ai_compliance", "sepsis_compliance")


@pytest.fixture(scope="module")
def result():
    """Alerts come from the app's compliance checks, which read the demo store only in demo mode."""
    import importlib

    mp = pytest.MonkeyPatch()
    for name in DEMO_MODULES:
        mod = importlib.import_module(name)
        if hasattr(mod, "USE_GRAPH_DEMO"):
            mp.setattr(mod, "USE_GRAPH_DEMO", True)
    try:
        yield gvf.run_comparison(DemoGraphStore("all"), scaling=False)
    finally:
        mp.undo()


def test_every_question_gets_the_same_answer_from_graph_and_fhir(result):
    assert result["patients"] == 120
    assert [q["id"] for q in result["questions"]] == ["Q1", "Q2", "Q3", "Q4", "Q5", "Q6"]
    for q in result["questions"]:
        assert q["same_answer"], q["id"]
        assert q["graph"]["requests"] == 1


def test_fhir_ties_on_one_record_and_fixed_cohorts_but_needs_joins_across_patients(result):
    by = {q["id"]: q["fhir"] for q in result["questions"]}
    assert by["Q1"]["requests"] == 1 and not by["Q1"]["client_side_join"]   # $everything
    assert by["Q2"]["requests"] == 1 and not by["Q2"]["client_side_join"]   # _has reverse chaining
    for qid in ("Q3", "Q4", "Q5"):
        assert by[qid]["client_side_join"] and by[qid]["requests"] >= 2


def test_fhir_resources_reference_their_patient():
    facts = gvf._store_facts(DemoGraphStore("synthetic"))
    res = gvf.build_fhir(facts, ["P1"])
    types = {r["resourceType"] for r in res}
    assert {"Patient", "Condition", "Practitioner", "PlanDefinition"} <= types
    for r in res:
        if r["resourceType"] in ("Condition", "MedicationRequest", "Procedure", "Observation"):
            assert r["subject"] == {"reference": "Patient/P1"}
    bundle = gvf.transaction_bundle(res)
    assert bundle["type"] == "transaction"
    assert bundle["entry"][0]["resource"]["resourceType"] == "SearchParameter"


def test_in_memory_server_search_semantics_and_paging():
    res = [{"resourceType": "Patient", "id": f"P{i}"} for i in range(5)] + [
        {"resourceType": "Condition", "id": f"c{i}", "subject": {"reference": f"Patient/P{i}"},
         "code": {"coding": [{"system": gvf.ICD10, "code": "I10" if i % 2 == 0 else "E11"}]}} for i in range(5)]
    srv = gvf.InMemoryFhirServer(res, page_size_cap=2)
    assert [r["id"] for r in srv.get_all(f"Condition?code={gvf.ICD10}|I10&_count=2")] == ["c0", "c2", "c4"]
    assert len(srv.log) == 2  # 3 matches at 2 per page
    assert {r["id"] for r in srv.get_all("Patient?_has:Condition:subject:code=E11")} == {"P1", "P3"}
    with pytest.raises(ValueError):
        srv.get_all("Condition?unknown=1")


def test_scaling_requests_grow_for_fhir_only():
    out = gvf.run_comparison(DemoGraphStore("mimic"), scaling=True)
    q3 = out["scaling"]["series"]["Q3"]
    assert q3[-1]["fhir_requests"] > q3[0]["fhir_requests"]
    assert all(p["graph_requests"] == 1 for p in q3)

