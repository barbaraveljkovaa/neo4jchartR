"""Tests for alert_triage.py: alerts ranked by clinical urgency."""
from __future__ import annotations

from alert_triage import IMPORTANT, ROUTINE, URGENT, triage, triage_all

ABX = {"description": "SOFA 6 >= 2: antibiotics not active (recommended within 1h).", "source": "sepsis"}
MAP_LOW = {"description": "MAP 60 < 65 mmHg: consider vasopressors if refractory to fluids.", "source": "sepsis"}
CULT = {"description": "Blood cultures should be ordered before or with first antibiotic dose.", "source": "sepsis"}
CHRONIC = {"description": "Wrong or missing drug: recommended 'Lisinopril' (DRUG1), actual none",
           "source": "protocol", "disease_id": "D1"}
PNEUMONIA = {"description": "Wrong or missing drug: recommended 'Amoxicillin' (DRUG6), actual none",
             "source": "protocol", "disease_id": "D6"}


def test_possible_sepsis_without_antibiotics_is_urgent():
    assert triage(ABX, {"sepsis3": True})["priority"] == URGENT
    assert triage(ABX, {})["priority"] == URGENT  # infection status unknown: assume possible sepsis


def test_no_documented_infection_downgrades_antibiotic_alert():
    t = triage(ABX, {"sepsis3": False, "suspected_infection": False, "lactate": 1.5})
    assert t["priority"] == IMPORTANT and "source" in t["triage_note"]
    assert triage(ABX, {"sepsis3": False, "suspected_infection": False, "lactate": 5})["priority"] == URGENT


def test_hypotension_urgency_depends_on_risk():
    assert triage(MAP_LOW, {"map": 60, "lactate": 1.0})["priority"] == IMPORTANT
    assert triage(MAP_LOW, {"map": 50})["priority"] == URGENT
    assert triage(MAP_LOW, {"map": 60, "suspected_infection": True})["priority"] == URGENT


def test_protocol_items():
    assert triage(CULT, {})["priority"] == IMPORTANT
    assert triage(PNEUMONIA, {})["priority"] == IMPORTANT
    assert triage(CHRONIC, {"map": 50})["priority"] == ROUTINE


def test_triage_all_sorts_most_urgent_first():
    out = triage_all([CHRONIC, CULT, ABX, MAP_LOW], {"map": 50, "sepsis3": True})
    assert [v["priority"] for v in out] == [URGENT, URGENT, IMPORTANT, ROUTINE]
    assert out[0]["description"].startswith("MAP")  # shock before antibiotics within the urgent tier
