"""Tests for clinical_holds.py and its use in ai_compliance.check_patient_compliance."""
from __future__ import annotations

import ai_compliance
import clinical_holds as ch

STABLE = {"map": 85, "lactate": 1.0, "creatinine": 0.9, "sofa_score": 0,
          "vasopressors_active": False, "antibiotics_active": False}
SHOCK = {**STABLE, "map": 54, "sofa_score": 6}


class TestHoldRules:
    def test_stable_patient_has_no_holds(self):
        for item in ("DRUG1", "DRUG2", "DRUG4", "DRUG7", "DRUG6"):
            assert ch.drug_hold(item, STABLE) is None
        assert ch.procedure_hold("PROC3", STABLE) is None
        assert ch.drug_hold("DRUG1", None) is None

    def test_ace_inhibitor_held_in_hypotension_with_evidence(self):
        h = ch.drug_hold("DRUG1", SHOCK)
        assert h["condition"] == "shock" and "MAP 54" in h["evidence"]

    def test_ace_inhibitor_held_on_vasopressors_and_in_aki(self):
        assert ch.drug_hold("DRUG1", {**STABLE, "vasopressors_active": True})["evidence"] == "on vasopressors"
        assert ch.drug_hold("DRUG1", {**STABLE, "creatinine": 2.4})["condition"] == "aki"

    def test_metformin_held_for_lactate_sepsis_or_renal(self):
        assert ch.drug_hold("DRUG2", {**STABLE, "lactate": 3.1})["condition"] == "hyperlactataemia"
        assert ch.drug_hold("DRUG2", {**STABLE, "sepsis3": True})["condition"] == "sepsis"
        assert ch.drug_hold("DRUG2", {**STABLE, "creatinine": 1.6})["condition"] == "renal_metformin"

    def test_nsaid_held_for_low_platelets(self):
        assert ch.drug_hold("DRUG4", {**STABLE, "sofa_coagulation": 2})["condition"] == "thrombocytopenia"

    def test_iron_deferred_in_infection_and_amoxicillin_covered_by_running_antibiotic(self):
        assert ch.drug_hold("DRUG7", {**STABLE, "suspected_infection": True})
        assert ch.drug_hold("DRUG6", {**STABLE, "antibiotics_active": True})["condition"] == "antibiotic_running"

    def test_elective_procedures_deferred_in_critical_illness_only(self):
        assert ch.procedure_hold("PROC3", SHOCK)["condition"] == "critical_illness"
        assert ch.procedure_hold("PROC2", SHOCK) is None  # HbA1c is still useful in the ICU


def _patch(monkeypatch, drugs=(), procs=()):
    monkeypatch.setattr(ai_compliance, "get_protocol_for_disease", lambda did: [{
        "drug_id": "DRUG1", "drug_name": "Lisinopril", "procedure_id": "PROC1", "procedure_name": "BP monitoring"}])
    monkeypatch.setattr(ai_compliance, "get_actual_patient_treatments", lambda pid, did: {
        "actual_drug_ids": list(drugs), "actual_drug_names": list(drugs),
        "actual_procedure_ids": list(procs), "actual_procedure_names": list(procs)})


def test_hold_replaces_violation(monkeypatch):
    _patch(monkeypatch, procs=["PROC1"])
    r = ai_compliance.check_patient_compliance("P79", "X", "D1", "Hypertension", clinical_state=SHOCK)
    assert r["compliant"] is True and r["violations"] == []
    assert r["holds"][0]["item_id"] == "DRUG1" and "MAP 54" in r["holds"][0]["text"]


def test_holds_can_be_disabled(monkeypatch):
    _patch(monkeypatch, procs=["PROC1"])
    r = ai_compliance.check_patient_compliance("P79", "X", "D1", "Hypertension",
                                               apply_clinical_holds=False, clinical_state=SHOCK)
    assert r["compliant"] is False and r["holds"] == []


def test_stable_patient_still_flagged(monkeypatch):
    _patch(monkeypatch, procs=["PROC1"])
    r = ai_compliance.check_patient_compliance("P1", "X", "D1", "Hypertension", clinical_state=STABLE)
    assert r["compliant"] is False and not r["holds"]
