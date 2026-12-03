"""
Context-aware exceptions to the chronic-disease protocols ("hold" rules).

The protocols in seed_data.py are outpatient standards (lisinopril for hypertension, metformin for
diabetes, spirometry for COPD, ...). In an acutely ill or ICU patient several of them must be
withheld, so a missing drug is correct care, not a violation:

  - ACE inhibitor (lisinopril): hold in hypotension / shock and in acute kidney injury.
  - Metformin: hold in shock, hyperlactataemia, sepsis and kidney injury (lactic acidosis risk).
  - NSAIDs: hold in kidney injury, hypotension / shock and thrombocytopenia.
  - Iron: defer during active infection / sepsis (poor oral absorption in inflammation, and IV iron
    is avoided in active infection).
  - Elective outpatient items (spirometry, joint imaging, counselling) are deferred during critical
    illness.
  - Amoxicillin for pneumonia: a broader-spectrum antibiotic already running counts as coverage.

Thresholds are deliberately simple and use only the ClinicalState fields the graph already has
(map, vasopressors_active, lactate, creatinine, sofa_* components, suspected_infection, sepsis3,
antibiotics_active). They are decision support, not orders; every hold carries its evidence.
"""
from __future__ import annotations

from typing import Any, Callable

MAP_HYPOTENSION = 65        # mmHg (Surviving Sepsis MAP target)
LACTATE_METFORMIN = 2.0     # mmol/L: Sepsis-3 septic-shock lactate threshold
CREATININE_AKI = 2.0        # mg/dL: SOFA renal >= 2; no baseline available, so absolute value
CREATININE_METFORMIN = 1.5  # mg/dL: conservative stop for metformin without an eGFR
PLATELETS_LOW_SOFA = 2      # SOFA coagulation >= 2 means platelets < 100 x10^3/uL


def _num(v: Any) -> float | None:
    try:
        return float(v) if v is not None and v != "" else None
    except (TypeError, ValueError):
        return None


def _findings(state: dict[str, Any] | None) -> dict[str, str]:
    """Named acute findings present in the clinical state, each with its evidence text."""
    if not state:
        return {}
    out: dict[str, str] = {}
    mean_ap = _num(state.get("map"))
    lactate = _num(state.get("lactate"))
    creat = _num(state.get("creatinine"))
    sofa = _num(state.get("sofa_score"))
    coag = _num(state.get("sofa_coagulation"))
    if state.get("vasopressors_active"):
        out["shock"] = "on vasopressors"
    elif mean_ap is not None and mean_ap < MAP_HYPOTENSION:
        out["shock"] = f"MAP {mean_ap:g} mmHg (< {MAP_HYPOTENSION})"
    if mean_ap is not None and mean_ap < MAP_HYPOTENSION:
        out["hypotension"] = f"MAP {mean_ap:g} mmHg (< {MAP_HYPOTENSION})"
    elif state.get("vasopressors_active"):
        out["hypotension"] = "on vasopressors"
    if lactate is not None and lactate >= LACTATE_METFORMIN:
        out["hyperlactataemia"] = f"lactate {lactate:g} mmol/L"
    if creat is not None and creat >= CREATININE_AKI:
        out["aki"] = f"creatinine {creat:g} mg/dL"
    if creat is not None and creat >= CREATININE_METFORMIN:
        out["renal_metformin"] = f"creatinine {creat:g} mg/dL"
    if coag is not None and coag >= PLATELETS_LOW_SOFA:
        out["thrombocytopenia"] = "platelets < 100 x10^3/uL (SOFA coagulation >= 2)"
    if state.get("sepsis3"):
        out["sepsis"] = "meets Sepsis-3"
    elif state.get("suspected_infection"):
        out["sepsis"] = "suspected infection"
    if state.get("sepsis3") or state.get("suspected_infection") or state.get("antibiotics_active"):
        out["infection"] = out.get("sepsis") or "on antibiotics"
    if (sofa is not None and sofa >= 2) or "shock" in out:
        out["critical_illness"] = f"SOFA {sofa:g}" if sofa is not None else out["shock"]
    if state.get("antibiotics_active"):
        out["antibiotic_running"] = "antibiotic already running"
    return out


# (item_id, ordered conditions, reason). The first matching condition is reported.
HoldRule = tuple[tuple[str, ...], str]
DRUG_HOLDS: dict[str, HoldRule] = {
    "DRUG1": (("shock", "hypotension", "aki"),
              "ACE inhibitor withheld: worsens hypotension and acute kidney injury."),
    "DRUG2": (("shock", "hyperlactataemia", "sepsis", "renal_metformin"),
              "Metformin withheld in acute illness: risk of lactic acidosis."),
    "DRUG4": (("aki", "shock", "thrombocytopenia"),
              "NSAID withheld: nephrotoxic and raises bleeding risk."),
    "DRUG7": (("infection",),
              "Iron deferred during active infection; restart after recovery."),
    "DRUG6": (("antibiotic_running",),
              "Pneumonia already covered by the antibiotic regimen in use."),
}
PROCEDURE_HOLDS: dict[str, HoldRule] = {
    "PROC3": (("critical_illness",), "Spirometry deferred: not feasible or meaningful during critical illness."),
    "PROC4": (("critical_illness",), "Elective joint imaging deferred during critical illness."),
    "PROC5": (("critical_illness",), "Outpatient counselling deferred until the patient is stable."),
}


def _match(rule: HoldRule | None, findings: dict[str, str]) -> dict[str, str] | None:
    if not rule:
        return None
    conditions, reason = rule
    for cond in conditions:
        if cond in findings:
            return {"condition": cond, "evidence": findings[cond], "reason": reason}
    return None


def drug_hold(drug_id: str | None, state: dict[str, Any] | None) -> dict[str, str] | None:
    """Why the recommended drug should be withheld now, or None if it should be given."""
    return _match(DRUG_HOLDS.get(drug_id or ""), _findings(state))


def procedure_hold(procedure_id: str | None, state: dict[str, Any] | None) -> dict[str, str] | None:
    """Why the recommended procedure should be deferred now, or None if it is due."""
    return _match(PROCEDURE_HOLDS.get(procedure_id or ""), _findings(state))


def default_state_loader() -> Callable[[str], dict[str, Any] | None]:
    from neo4j_ops import get_patient_clinical_state

    def load(patient_id: str) -> dict[str, Any] | None:
        try:
            return get_patient_clinical_state(patient_id)
        except Exception:
            return None

    return load
