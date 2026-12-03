"""
Alert triage: rank every violation by clinical urgency so the most dangerous gaps come first.

Priorities
  1 Urgent     life-threatening and time-critical (untreated shock, possible sepsis without antibiotics)
  2 Important  needs attention this shift (cultures before antibiotics, moderate hypotension,
               antibiotic for pneumonia, sepsis criteria without a documented infection)
  3 Routine    chronic-disease protocol items (BP monitoring, HbA1c, inhaled steroid, ...)

The ranking uses the violation's source and text (sepsis_compliance.py / ai_compliance.py) plus the
patient's clinical state. A violation keeps its original "severity"; triage adds "priority",
"priority_label" and "triage_note". Decision support only: thresholds are simple and visible here.
"""
from __future__ import annotations

from typing import Any

URGENT, IMPORTANT, ROUTINE = 1, 2, 3
LABELS = {URGENT: "Urgent", IMPORTANT: "Important", ROUTINE: "Routine"}
ACUTE_PROTOCOL_DISEASES = {"D6"}  # pneumonia: an acute infection, not a chronic-care item


def _num(v: Any) -> float | None:
    try:
        return float(v) if v is not None and v != "" else None
    except (TypeError, ValueError):
        return None


def _infection_evidence(state: dict[str, Any]) -> bool | None:
    """True / False when the state records it (MIMIC-IV), None when unknown (hand-written samples)."""
    if state.get("sepsis3") or state.get("suspected_infection"):
        return True
    if "sepsis3" in state or "suspected_infection" in state:
        return False
    return None


def classify(text: str, source: str | None) -> str:
    t = (text or "").lower()
    if "antibiotics not active" in t or "antibiotics recommended" in t:
        return "sepsis_antibiotics"
    if t.startswith("map ") and "vasopressor" in t:
        return "sepsis_hypotension"
    if "blood cultures" in t:
        return "sepsis_cultures"
    if "wrong or missing drug" in t:
        return "protocol_drug"
    if "wrong or missing procedure" in t:
        return "protocol_procedure"
    return "sepsis_other" if source == "sepsis" else "protocol_other"


# order inside a priority tier
KIND_ORDER = {"sepsis_hypotension": 0, "sepsis_antibiotics": 1, "sepsis_cultures": 2, "sepsis_other": 3,
              "protocol_drug": 4, "protocol_procedure": 5, "protocol_other": 6}


def triage(violation: dict[str, Any], state: dict[str, Any] | None) -> dict[str, Any]:
    """Return priority, priority_label, triage_note and rank for one violation."""
    state = state or {}
    text = violation.get("description") or violation.get("text") or ""
    kind = classify(text, violation.get("source"))
    map_val, lactate = _num(state.get("map")), _num(state.get("lactate"))
    infection = _infection_evidence(state)

    if kind == "sepsis_antibiotics":
        if infection is False and not (lactate is not None and lactate > 4):
            prio, note = IMPORTANT, "Organ dysfunction without a documented infection: confirm a source before antibiotics."
        else:
            prio, note = URGENT, "Possible sepsis without antibiotics: Hour-1 bundle gap."
    elif kind == "sepsis_hypotension":
        if (map_val is not None and map_val < 55) or (lactate is not None and lactate >= 4) or infection:
            prio, note = URGENT, "Hypotension without vasopressors in a high-risk patient: possible untreated shock."
        else:
            prio, note = IMPORTANT, "MAP below 65 mmHg: reassess fluids and need for vasopressors."
    elif kind == "sepsis_cultures":
        prio, note = IMPORTANT, "Cultures should precede antibiotics to guide therapy."
    elif kind == "protocol_drug" and violation.get("disease_id") in ACUTE_PROTOCOL_DISEASES:
        prio, note = IMPORTANT, "Treatment for an acute infection is missing."
    elif kind == "sepsis_other":
        prio, note = IMPORTANT, "Sepsis guideline item to review."
    else:
        prio, note = ROUTINE, "Chronic-disease protocol item: review when the patient is stable."
    return {"priority": prio, "priority_label": LABELS[prio], "triage_note": note,
            "rank": prio * 10 + KIND_ORDER.get(kind, 9), "kind": kind}


def triage_all(violations: list[dict[str, Any]], state: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Annotate and sort a patient's violations, most urgent first (held items excluded by callers)."""
    out = [{**v, **triage(v, state)} for v in violations]
    out.sort(key=lambda v: v["rank"])
    return out
