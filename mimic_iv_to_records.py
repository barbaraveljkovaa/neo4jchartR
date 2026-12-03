"""
Convert MIMIC-IV CSV tables into patient records for import_mimic_sample_patients.py.

Works with the open MIMIC-IV Clinical Database Demo (100 patients, ODbL, no login)
and, unchanged, with the full credentialed MIMIC-IV release on your own machine.

The clinical logic follows MIT-LCP/mimic-code (https://github.com/MIT-LCP/mimic-code),
mimic-iv/concepts:
  - firstday/first_day_sofa.sql + score/sofa.sql   -> first-24h SOFA and its six components
  - medication/antibiotic.sql                      -> which prescriptions count as antibiotics
  - sepsis/suspicion_of_infection.sql              -> antibiotic + culture time windows
  - sepsis/sepsis3.sql                             -> Sepsis-3 = SOFA >= 2 and suspected infection
  - measurement/urine_output.sql, gcs.sql, vitalsign.sql, bg.sql -> item ids
It is a compact Python port for one ICU stay per patient, not a byte-for-byte replica:
see "Simplifications" in docs/MIMIC_IV.md.

Usage:
  python mimic_iv_to_records.py --download-demo            # fetch demo into data/mimic-iv-demo/
  python mimic_iv_to_records.py --mimic-dir data/mimic-iv-demo
  python import_mimic_sample_patients.py --file data/mimic_iv_demo_patients.json

For full MIMIC-IV, point --mimic-dir at your local copy (folder holding hosp/ and icu/)
and write to a git-ignored output (default for non-demo: data/mimic_iv_full_patients.json).
Never commit full MIMIC-IV data: the PhysioNet data use agreement forbids sharing it.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterator

ROOT = Path(__file__).resolve().parent
DEMO_DIR = ROOT / "data" / "mimic-iv-demo"
DEMO_OUT = ROOT / "data" / "mimic_iv_demo_patients.json"
FULL_OUT = ROOT / "data" / "mimic_iv_full_patients.json"
DEMO_TRENDS = ROOT / "data" / "mimic_iv_demo_trends.json"
DEMO_URL = "https://physionet.org/files/mimic-iv-demo/2.2"
DEMO_TABLES = [
    "hosp/patients", "hosp/admissions", "hosp/diagnoses_icd", "hosp/d_icd_diagnoses",
    "hosp/labevents", "hosp/d_labitems", "hosp/prescriptions", "hosp/microbiologyevents",
    "icu/icustays", "icu/chartevents", "icu/inputevents", "icu/outputevents",
]

FIRST_DAY = timedelta(hours=24)
TREND_HOURS = 72                               # bedside trends: first 3 ICU days
TREND_WINDOW = timedelta(hours=TREND_HOURS)
TREND_LAB_LEAD = timedelta(hours=6)            # labs drawn in the ED / ward just before ICU admission

# ---------------------------------------------------------------- item ids (mimic-code)
CH_MAP = {220052, 220181, 225312}            # arterial / NIBP / ART mean BP
CH_SBP = {220179, 220050, 225309}
CH_RESP = {220210, 224690}
CH_GCS_EYE, CH_GCS_VERBAL, CH_GCS_MOTOR = 220739, 223900, 223901
CH_FIO2 = 223835
CH_VENT_MODE = {223849, 229314}              # ventilator mode / Hamilton mode => ventilated
CH_O2_DEVICE = 226732
CH_HR, CH_SPO2, CH_TEMP_F, CH_TEMP_C = 220045, 220277, 223761, 223762
# vital-sign trends: key -> (item ids, plausible range); temperature is stored in Celsius
TREND_VITALS = {
    "map": (CH_MAP, (10, 250)),
    "hr": ({CH_HR}, (10, 300)),
    "spo2": ({CH_SPO2}, (30, 100.1)),
    "temp": ({CH_TEMP_F, CH_TEMP_C}, (25, 45)),
}
TREND_CHART_ITEMS = set().union(*(items for items, _ in TREND_VITALS.values()))
CHART_ITEMS = CH_MAP | CH_SBP | CH_RESP | {CH_GCS_EYE, CH_GCS_VERBAL, CH_GCS_MOTOR, CH_FIO2, CH_O2_DEVICE} | CH_VENT_MODE

LAB_CREAT, LAB_LACTATE, LAB_BILI, LAB_PLT = 50912, 50813, 50885, 51265
LAB_PO2, LAB_FIO2, LAB_SPECIMEN = 50821, 50816, 52033
LAB_WBC, LAB_HGB = 51301, 51222
DISPLAY_LABS = [LAB_LACTATE, LAB_CREAT, LAB_WBC, LAB_PLT, LAB_BILI, LAB_HGB]
LAB_ITEMS = {LAB_CREAT, LAB_LACTATE, LAB_BILI, LAB_PLT, LAB_PO2, LAB_FIO2, LAB_SPECIMEN, LAB_WBC, LAB_HGB}

IN_NOREPI, IN_EPI, IN_DOPA, IN_DOBU, IN_PHENYL, IN_VASOPRESSIN = 221906, 221289, 221662, 221653, 221749, 222315
VASO_ITEMS = {IN_NOREPI, IN_EPI, IN_DOPA, IN_DOBU, IN_PHENYL, IN_VASOPRESSIN}
VASO_NAMES = {IN_NOREPI: "Norepinephrine", IN_EPI: "Epinephrine", IN_DOPA: "Dopamine",
              IN_DOBU: "Dobutamine", IN_PHENYL: "Phenylephrine", IN_VASOPRESSIN: "Vasopressin"}

URINE_ITEMS = {226559, 226560, 226561, 226584, 226563, 226564, 226565, 226567, 226557, 226558, 227488, 227489}

# medication/antibiotic.sql: substring match on LOWER(drug)
ANTIBIOTIC_TERMS = (
    "adoxa", "ala-tet", "alodox", "amikacin", "amikin", "amoxicill", "amphotericin", "anidulafungin",
    "ancef", "clavulanate", "ampicillin", "augmentin", "avelox", "avidoxy", "azactam", "azithromycin",
    "aztreonam", "axetil", "bactocill", "bactrim", "bactroban", "bethkis", "biaxin", "bicillin l-a",
    "cayston", "cefazolin", "cedax", "cefoxitin", "ceftazidime", "cefaclor", "cefadroxil", "cefdinir",
    "cefditoren", "cefepime", "cefotan", "cefotetan", "cefotaxime", "ceftaroline", "cefpodoxime",
    "cefpirome", "cefprozil", "ceftibuten", "ceftin", "ceftriaxone", "cefuroxime", "cephalexin",
    "cephalothin", "cephapririn", "chloramphenicol", "cipro", "claforan", "clarithromycin", "cleocin",
    "clindamycin", "cubicin", "dicloxacillin", "dirithromycin", "doryx", "doxycy", "duricef", "dynacin",
    "ery-tab", "eryped", "eryc", "erythrocin", "erythromycin", "factive", "flagyl", "fortaz",
    "furadantin", "garamycin", "gentamicin", "kanamycin", "keflex", "kefzol", "ketek", "levaquin",
    "levofloxacin", "lincocin", "linezolid", "macrobid", "macrodantin", "maxipime", "mefoxin",
    "metronidazole", "meropenem", "methicillin", "minocin", "minocycline", "monodox", "monurol",
    "morgidox", "moxatag", "moxifloxacin", "mupirocin", "myrac", "nafcillin", "neomycin",
    "nicazel doxy 30", "nitrofurantoin", "norfloxacin", "noroxin", "ocudox", "ofloxacin", "omnicef",
    "oracea", "oraxyl", "oxacillin", "pc pen vk", "pce dispertab", "panixine", "pediazole",
    "penicillin", "periostat", "pfizerpen", "piperacillin", "tazobactam", "primsol", "proquin",
    "raniclor", "rifadin", "rifampin", "rocephin", "smz-tmp", "septra", "septra ds", "solodyn",
    "spectracef", "streptomycin", "sulfadiazine", "sulfamethoxazole", "trimethoprim", "sulfatrim",
    "sulfisoxazole", "suprax", "synercid", "tazicef", "tetracycline", "timentin", "tobramycin",
    "unasyn", "vancocin", "vancomycin", "vantin", "vibativ", "vibra-tabs", "vibramycin", "zinacef",
    "zithromax", "zosyn", "zyvox",
)
ANTIBIOTIC_EXCLUDED_ROUTES = {"OU", "OS", "OD", "AU", "AS", "AD", "TP"}
ANTIBIOTIC_EXCLUDED_TERMS = ("cream", "desensitization", "ophth oint", "gel")

# App disease catalogue (seed_data.py D1-D8) <- ICD-10 / ICD-9 code prefixes
DISEASE_ICD_PREFIXES = {
    "D1": {10: ("I10", "I11", "I12", "I13", "I15", "I16"), 9: ("401", "402", "403", "404", "405")},
    "D2": {10: ("E11",), 9: ("2500", "2501", "2502", "2503", "2504", "2505", "2506", "2507", "2508", "2509")},
    "D3": {10: ("J45",), 9: ("493",)},
    "D4": {10: ("M15", "M16", "M17", "M18", "M19"), 9: ("715",)},
    "D5": {10: ("F41",), 9: ("3000",)},
    "D6": {10: ("J12", "J13", "J14", "J15", "J16", "J17", "J18"), 9: ("480", "481", "482", "483", "484", "485", "486")},
    "D7": {10: ("D50", "D51", "D52", "D53", "D55", "D56", "D57", "D58", "D59", "D60", "D61", "D62", "D63", "D64"),
           9: ("280", "281", "282", "283", "284", "285")},
    "D8": {10: ("J44",), 9: ("491", "492", "496")},
}
# ICD-9 type 1 diabetes ends in 1 or 3 (250.x1 / 250.x3): keep only type 2 / unspecified.
SEPSIS_ICD_PREFIXES = {10: ("A40", "A41", "R652"), 9: ("0380", "0381", "0382", "0383", "0384", "0388", "0389", "99591", "99592", "78552")}
SYMPTOM_ICD_PREFIXES = {10: ("R",), 9: ("78",)}


# App drug catalogue (seed_data.py DRUG1-15) <- substrings of MIMIC prescriptions.drug (lower case).
# Checked in order; a prescription can map to several app drugs (e.g. sertraline -> SSRI + Sertraline).
DRUG_TERMS: dict[str, tuple[str, ...]] = {
    "DRUG1": ("lisinopril",),
    "DRUG2": ("metformin",),
    "DRUG3": ("fluticasone propionate 110", "flovent", "beclomethasone", "budesonide", "mometasone inh", "qvar"),
    "DRUG4": ("ketorolac", "naproxen", "ibuprofen", "celecoxib", "meloxicam", "indomethacin", "diclofenac"),
    "DRUG5": ("sertraline", "citalopram", "fluoxetine", "paroxetine", "fluvoxamine"),
    "DRUG6": ("amoxicillin",),
    "DRUG7": ("ferrous", "iron sucrose", "ferric", "polysaccharide iron"),
    "DRUG8": ("albuterol",),
    "DRUG9": ("azithromycin",),
    "DRUG10": ("ferrous sulfate",),
    "DRUG11": ("salmeterol", "formoterol", "advair", "symbicort", "vilanterol"),
    "DRUG12": ("amlodipine",),
    "DRUG13": ("sertraline",),
    "DRUG14": ("ibuprofen",),
    "DRUG15": ("omeprazole",),
}
# App procedures evidenced by MIMIC lab tests (whole admission) or ICU charting.
PROCEDURE_LAB_ITEMS: dict[str, set[int]] = {
    "PROC2": {50852},                        # % Hemoglobin A1c
    "PROC7": {51301, 51279, 51222},          # CBC: WBC, RBC, hemoglobin
    "PROC8": {50924, 50952, 50998},          # ferritin, iron, transferrin
    "PROC9": {50931, 50809},                 # glucose (chem / blood gas)
    "PROC10": {51491, 51498, 51486},         # urinalysis pH, specific gravity, leukocytes
}
PROC_BP_MONITORING = "PROC1"                 # any charted arterial / non-invasive BP


def map_drugs(drug: str) -> list[str]:
    d = (drug or "").lower()
    return [did for did, terms in DRUG_TERMS.items() if any(t in d for t in terms)]


# ---------------------------------------------------------------- helpers
def _ts(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        try:
            return datetime.strptime(s[:10], "%Y-%m-%d")
        except ValueError:
            return None


def _num(s: str | None) -> float | None:
    try:
        return float(s) if s not in (None, "") else None
    except ValueError:
        return None


def _rows(mimic_dir: Path, table: str) -> Iterator[dict]:
    for path in (mimic_dir / f"{table}.csv.gz", mimic_dir / f"{table}.csv"):
        if path.is_file():
            opener = gzip.open if path.suffix == ".gz" else open
            with opener(path, "rt", encoding="utf-8", newline="") as f:
                yield from csv.DictReader(f)
            return
    raise FileNotFoundError(f"Missing MIMIC-IV table {table}(.csv.gz) under {mimic_dir}")


def _in(t: datetime | None, start: datetime, end: datetime) -> bool:
    return t is not None and start <= t <= end


def download_demo(dest: Path = DEMO_DIR) -> Path:
    for table in DEMO_TABLES:
        out = dest / f"{table}.csv.gz"
        if out.is_file():
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        print(f"downloading {table} ...")
        urllib.request.urlretrieve(f"{DEMO_URL}/{table}.csv.gz", out)
    return dest


def is_antibiotic(drug: str, route: str, drug_type: str) -> bool:
    d = (drug or "").lower()
    r = route or ""
    if drug_type == "BASE" or r in ANTIBIOTIC_EXCLUDED_ROUTES or "ear" in r.lower() or "eye" in r.lower():
        return False
    if any(t in d for t in ANTIBIOTIC_EXCLUDED_TERMS):
        return False
    return any(t in d for t in ANTIBIOTIC_TERMS)


def map_disease(icd_code: str, icd_version: int) -> str | None:
    code = (icd_code or "").strip().upper()
    for did, by_version in DISEASE_ICD_PREFIXES.items():
        if code.startswith(by_version.get(icd_version, ())):
            if did == "D2" and icd_version == 9 and code[-1:] in ("1", "3"):
                return None
            return did
    return None


def is_sepsis_code(icd_code: str, icd_version: int) -> bool:
    return (icd_code or "").upper().startswith(SEPSIS_ICD_PREFIXES.get(icd_version, ()))


def is_symptom_code(icd_code: str, icd_version: int) -> bool:
    return (icd_code or "").upper().startswith(SYMPTOM_ICD_PREFIXES.get(icd_version, ()))


# ---------------------------------------------------------------- SOFA (score/sofa.sql)
def sofa_components(*, pf_vent: float | None, pf_novent: float | None, platelet_min: float | None,
                    bilirubin_max: float | None, map_min: float | None, rate_dopamine: float | None,
                    rate_dobutamine: float | None, rate_epinephrine: float | None,
                    rate_norepinephrine: float | None, gcs_min: float | None,
                    creatinine_max: float | None, uo_24h: float | None) -> dict[str, int | None]:
    if pf_vent is not None and pf_vent < 100:
        resp = 4
    elif pf_vent is not None and pf_vent < 200:
        resp = 3
    elif (pf_novent is not None and pf_novent < 300) or (pf_vent is not None and pf_vent < 300):
        resp = 2
    elif (pf_novent is not None and pf_novent < 400) or (pf_vent is not None and pf_vent < 400):
        resp = 1
    elif pf_vent is None and pf_novent is None:
        resp = None
    else:
        resp = 0

    coag = None if platelet_min is None else 4 if platelet_min < 20 else 3 if platelet_min < 50 else 2 if platelet_min < 100 else 1 if platelet_min < 150 else 0
    liver = None if bilirubin_max is None else 4 if bilirubin_max >= 12 else 3 if bilirubin_max >= 6 else 2 if bilirubin_max >= 2 else 1 if bilirubin_max >= 1.2 else 0

    dopa, dobu, epi, ne = rate_dopamine, rate_dobutamine, rate_epinephrine, rate_norepinephrine
    if (dopa or 0) > 15 or (epi or 0) > 0.1 or (ne or 0) > 0.1:
        cardio = 4
    elif (dopa or 0) > 5 or epi is not None or ne is not None:
        cardio = 3
    elif (dopa or 0) > 0 or (dobu or 0) > 0:
        cardio = 2
    elif map_min is not None and map_min < 70:
        cardio = 1
    elif all(v is None for v in (map_min, dopa, dobu, epi, ne)):
        cardio = None
    else:
        cardio = 0

    cns = None if gcs_min is None else 1 if 13 <= gcs_min <= 14 else 2 if 10 <= gcs_min <= 12 else 3 if 6 <= gcs_min <= 9 else 4 if gcs_min < 6 else 0

    cr, uo = creatinine_max, uo_24h
    if (cr is not None and cr >= 5.0) or (uo is not None and uo < 200):
        renal = 4
    elif (cr is not None and cr >= 3.5) or (uo is not None and uo < 500):
        renal = 3
    elif cr is not None and cr >= 2.0:
        renal = 2
    elif cr is not None and cr >= 1.2:
        renal = 1
    elif cr is None and uo is None:
        renal = None
    else:
        renal = 0

    comps = {"respiration": resp, "coagulation": coag, "liver": liver,
             "cardiovascular": cardio, "cns": cns, "renal": renal}
    comps["sofa"] = sum(v or 0 for v in comps.values())
    return comps


def suspected_infection(abx_times: list[datetime], culture_times: list[datetime]) -> datetime | None:
    """suspicion_of_infection.sql: culture <=72h before abx, or abx then culture within 24h.
    Returns the earliest suspected-infection time (the earlier of the pair), else None."""
    best = None
    for a in abx_times:
        for c in culture_times:
            if a - timedelta(hours=72) <= c <= a or a <= c <= a + timedelta(hours=24):
                t = min(a, c)
                best = t if best is None or t < best else best
    return best


# ---------------------------------------------------------------- conversion
def _hours(t: datetime, intime: datetime) -> float:
    return round((t - intime).total_seconds() / 3600, 2)


def _drug_label(drug: str) -> str:
    """'CeftriaXONE' (tall-man lettering) -> 'Ceftriaxone'."""
    d = " ".join(drug.split())
    return d[:1].upper() + d[1:].lower()


def build_trends(intime: datetime, outtime: datetime | None,
                 chart_rows: list[tuple[datetime, int, float | None]],
                 lactate_rows: list[tuple[datetime, float | None]],
                 vaso_rows: list[tuple[datetime, datetime, int, float | None, str]],
                 abx_rows: list[tuple[datetime, datetime | None, str]],
                 culture_rows: list[tuple[datetime, str, bool]]) -> dict:
    """Bedside trends for the first TREND_HOURS of the ICU stay, times in hours from ICU admission.

    Every charted reading is kept (no averaging) so dips that drive alerts stay visible.
    Infusions and antibiotics are intervals clipped to the window; cultures are time points."""
    end_h = TREND_HOURS
    if outtime:
        end_h = min(end_h, max(1.0, _hours(outtime, intime)))
    lo_h = -TREND_LAB_LEAD.total_seconds() / 3600

    def clip(a: float, b: float, lo: float = 0.0) -> tuple[float, float] | None:
        a, b = max(a, lo), min(b, end_h)
        return (round(a, 2), round(b, 2)) if b > a else None

    vitals: dict[str, list[list[float]]] = {k: [] for k in TREND_VITALS}
    for t, item, v in sorted(chart_rows):
        if v is None:
            continue
        if item == CH_TEMP_F:
            v = (v - 32) * 5 / 9
        h = _hours(t, intime)
        if h > end_h:
            continue
        for key, (items, (lo, hi)) in TREND_VITALS.items():
            if item in items and lo <= v < hi:
                vitals[key].append([h, round(v, 1)])

    lactate = sorted({(_hours(t, intime), round(v, 1)) for t, v in lactate_rows
                      if v is not None and 0 < v < 30 and _hours(t, intime) <= end_h})

    vasopressors = []
    for start, stop, item, rate, uom in sorted(vaso_rows):
        span = clip(_hours(start, intime), _hours(stop, intime))
        if span:
            vasopressors.append({"drug": VASO_NAMES.get(item, str(item)), "start_h": span[0], "end_h": span[1],
                                 "rate": round(rate, 3) if rate is not None else None, "rate_unit": uom})

    antibiotics = []
    for start, stop, drug in sorted(abx_rows, key=lambda x: x[0]):
        span = clip(_hours(start, intime), _hours(stop, intime) if stop else end_h, lo_h)
        if span:
            antibiotics.append({"drug": _drug_label(drug), "start_h": span[0], "end_h": span[1]})

    cultures = sorted(({"h": _hours(t, intime), "specimen": spec, "positive": pos}
                       for t, spec, pos in culture_rows if lo_h <= _hours(t, intime) <= end_h),
                      key=lambda c: c["h"])

    return {"window_h": [lo_h, end_h], "icu_admit": intime.isoformat(sep=" "),
            "vitals": vitals, "lactate": [list(x) for x in lactate],
            "vasopressors": vasopressors, "antibiotics": antibiotics, "cultures": cultures}


def build_records(mimic_dir: Path, limit: int | None = None) -> list[dict]:
    patients = {r["subject_id"]: r for r in _rows(mimic_dir, "hosp/patients")}
    admissions = {r["hadm_id"]: r for r in _rows(mimic_dir, "hosp/admissions")}

    # first ICU stay per subject
    stays: dict[str, dict] = {}
    for r in _rows(mimic_dir, "icu/icustays"):
        r["_in"], r["_out"] = _ts(r["intime"]), _ts(r["outtime"])
        cur = stays.get(r["subject_id"])
        if cur is None or r["_in"] < cur["_in"]:
            stays[r["subject_id"]] = r
    subjects = sorted(stays, key=int)[: limit or None]
    wanted = set(subjects)
    stay_ids = {stays[s]["stay_id"]: s for s in subjects}
    hadm_ids = {stays[s]["hadm_id"] for s in subjects}

    icd_titles: dict[tuple[str, int], str] = {}
    diag: dict[str, list[tuple[int, str, int]]] = defaultdict(list)
    for r in _rows(mimic_dir, "hosp/diagnoses_icd"):
        if r["hadm_id"] in hadm_ids:
            diag[r["hadm_id"]].append((int(r["seq_num"]), r["icd_code"], int(r["icd_version"])))
    needed_codes = {(c, v) for lst in diag.values() for _, c, v in lst}
    for r in _rows(mimic_dir, "hosp/d_icd_diagnoses"):
        key = (r["icd_code"], int(r["icd_version"]))
        if key in needed_codes:
            icd_titles[key] = r["long_title"]

    lab_names = {int(r["itemid"]): r["label"] for r in _rows(mimic_dir, "hosp/d_labitems")}

    # --- per-stay first-day collections
    chart: dict[str, dict[int, list[tuple[datetime, float | None, str]]]] = defaultdict(lambda: defaultdict(list))
    trend_chart: dict[str, list[tuple[datetime, int, float | None]]] = defaultdict(list)
    for r in _rows(mimic_dir, "icu/chartevents"):
        sid = r["stay_id"]
        if sid not in stay_ids:
            continue
        item = int(r["itemid"])
        if item not in CHART_ITEMS and item not in TREND_CHART_ITEMS:
            continue
        st = stays[stay_ids[sid]]
        t = _ts(r["charttime"])
        if item in CHART_ITEMS and _in(t, st["_in"], st["_in"] + FIRST_DAY):
            chart[sid][item].append((t, _num(r["valuenum"]), r["value"]))
        if item in TREND_CHART_ITEMS and _in(t, st["_in"], st["_in"] + TREND_WINDOW):
            trend_chart[sid].append((t, item, _num(r["valuenum"])))

    lab_procs_by_item = {i: pid for pid, items in PROCEDURE_LAB_ITEMS.items() for i in items}
    procedures: dict[str, set[str]] = defaultdict(set)
    labs: dict[str, list[dict]] = defaultdict(list)
    trend_lactate: dict[str, list[tuple[datetime, float | None]]] = defaultdict(list)
    for r in _rows(mimic_dir, "hosp/labevents"):
        s = r["subject_id"]
        if s not in wanted:
            continue
        item = int(r["itemid"])
        if item in lab_procs_by_item and r["hadm_id"] == stays[s]["hadm_id"]:
            procedures[s].add(lab_procs_by_item[item])
        if item not in LAB_ITEMS:
            continue
        st = stays[s]
        t = _ts(r["charttime"])
        if item == LAB_LACTATE and _in(t, st["_in"] - TREND_LAB_LEAD, st["_in"] + TREND_WINDOW):
            trend_lactate[s].append((t, _num(r["valuenum"])))
        # mimic-code first_day_lab uses intime - 6h .. intime + 24h
        if _in(t, st["_in"] - timedelta(hours=6), st["_in"] + FIRST_DAY):
            labs[s].append({**r, "_t": t, "_v": _num(r["valuenum"]), "_item": int(r["itemid"])})

    vaso: dict[str, dict[int, list[float | None]]] = defaultdict(lambda: defaultdict(list))
    trend_vaso: dict[str, list[tuple[datetime, datetime, int, float | None, str]]] = defaultdict(list)
    for r in _rows(mimic_dir, "icu/inputevents"):
        sid = r["stay_id"]
        if sid not in stay_ids or int(r["itemid"]) not in VASO_ITEMS:
            continue
        st = stays[stay_ids[sid]]
        start, end = _ts(r["starttime"]), _ts(r["endtime"])
        if start and end and start <= st["_in"] + TREND_WINDOW and end >= st["_in"]:
            trend_vaso[sid].append((start, end, int(r["itemid"]), _num(r["rate"]), r.get("rateuom") or ""))
        if start and end and start <= st["_in"] + FIRST_DAY and end >= st["_in"]:
            rate = _num(r["rate"]) if r.get("rateuom") == "mcg/kg/min" else None
            vaso[sid][int(r["itemid"])].append(rate)

    urine: dict[str, float] = defaultdict(float)
    has_urine: set[str] = set()
    for r in _rows(mimic_dir, "icu/outputevents"):
        sid = r["stay_id"]
        if sid not in stay_ids or int(r["itemid"]) not in URINE_ITEMS:
            continue
        st = stays[stay_ids[sid]]
        if _in(_ts(r["charttime"]), st["_in"], st["_in"] + FIRST_DAY):
            v = _num(r["value"]) or 0.0
            urine[sid] += -v if int(r["itemid"]) == 227488 and v > 0 else v
            has_urine.add(sid)

    abx: dict[str, list[tuple[datetime, datetime | None, str]]] = defaultdict(list)
    drugs: dict[str, set[str]] = defaultdict(set)
    for r in _rows(mimic_dir, "hosp/prescriptions"):
        if r["hadm_id"] in hadm_ids and r["hadm_id"] == stays[r["subject_id"]]["hadm_id"]:
            drugs[r["subject_id"]].update(map_drugs(r["drug"]))
        if r["hadm_id"] in hadm_ids and is_antibiotic(r["drug"], r["route"], r["drug_type"]):
            t = _ts(r["starttime"])
            if t:
                abx[r["subject_id"]].append((t, _ts(r["stoptime"]), r["drug"]))

    cultures: dict[str, dict[str, tuple[datetime, str, bool]]] = defaultdict(dict)
    for r in _rows(mimic_dir, "hosp/microbiologyevents"):
        s = r["subject_id"]
        if s not in wanted:
            continue
        t = _ts(r["charttime"]) or _ts(r["chartdate"])
        if not t:
            continue
        positive = bool(r["org_name"]) and r["org_name"] != "CANCELLED" and r["org_itemid"] not in ("90856", "90760")
        prev = cultures[s].get(r["micro_specimen_id"])
        cultures[s][r["micro_specimen_id"]] = (t, r["spec_type_desc"], positive or bool(prev and prev[2]))

    records = []
    for s in subjects:
        st, sid = stays[s], stays[s]["stay_id"]
        intime, day_end = st["_in"], st["_in"] + FIRST_DAY
        pat, adm = patients.get(s, {}), admissions.get(st["hadm_id"], {})
        ch, lb = chart[sid], labs[s]

        def lab_vals(item: int) -> list[float]:
            return [x["_v"] for x in lb if x["_item"] == item and x["_v"] is not None]

        def chart_vals(items, lo=0.0, hi=400.0) -> list[float]:
            items = items if isinstance(items, (set, frozenset)) else {items}
            return [v for i in items for _, v, _ in ch.get(i, []) if v is not None and lo < v < hi]

        map_vals = chart_vals(CH_MAP, 0, 300)
        sbp_vals = chart_vals(CH_SBP, 0, 400)
        rr_vals = chart_vals(CH_RESP, 0, 70)

        # GCS: sum components charted at the same time; verbal 'No Response-ETT' scored as 0 (mimic-code)
        gcs_by_t: dict[datetime, dict[str, float]] = defaultdict(dict)
        for item, key in ((CH_GCS_EYE, "e"), (CH_GCS_VERBAL, "v"), (CH_GCS_MOTOR, "m")):
            for t, v, raw in ch.get(item, []):
                if item == CH_GCS_VERBAL and raw == "No Response-ETT":
                    v = 0.0
                if v is not None:
                    gcs_by_t[t][key] = v
        gcs_vals = [sum(c.values()) for c in gcs_by_t.values() if len(c) == 3]

        # PaO2/FiO2 from arterial blood gas specimens
        specimen_type = {x["specimen_id"]: x["value"] for x in lb if x["_item"] == LAB_SPECIMEN}
        fio2_chart = sorted((t, v) for t, v, _ in ch.get(CH_FIO2, []) if v is not None and 20 <= v <= 100)
        ventilated = any(ch.get(i) for i in CH_VENT_MODE) or any(
            raw and ("endotracheal" in raw.lower() or "trach" in raw.lower()) for _, _, raw in ch.get(CH_O2_DEVICE, []))
        pf_ratios = []
        for x in lb:
            if x["_item"] != LAB_PO2 or x["_v"] is None:
                continue
            if specimen_type.get(x["specimen_id"]) not in (None, "ART.", "ART"):
                continue
            fio2 = next((y["_v"] for y in lb if y["_item"] == LAB_FIO2 and y["specimen_id"] == x["specimen_id"] and y["_v"]), None)
            if fio2 is None:
                prior = [v for t, v in fio2_chart if t <= x["_t"] and x["_t"] - t <= timedelta(hours=4)]
                fio2 = prior[-1] if prior else None
            if fio2:
                fio2 = fio2 / 100 if fio2 > 1 else fio2
                pf_ratios.append(x["_v"] / fio2)
        pf_min = min(pf_ratios) if pf_ratios else None

        rates = vaso[sid]
        observed_h = ((min(st["_out"], day_end) if st["_out"] else day_end) - intime).total_seconds() / 3600

        def max_rate(item: int) -> float | None:
            if item not in rates:
                return None
            vals = [r for r in rates[item] if r is not None]
            return max(vals) if vals else 0.0

        comps = sofa_components(
            pf_vent=pf_min if ventilated else None,
            pf_novent=None if ventilated else pf_min,
            platelet_min=min(lab_vals(LAB_PLT), default=None),
            bilirubin_max=max(lab_vals(LAB_BILI), default=None),
            map_min=min(map_vals, default=None),
            rate_dopamine=max_rate(IN_DOPA), rate_dobutamine=max_rate(IN_DOBU),
            rate_epinephrine=max_rate(IN_EPI), rate_norepinephrine=max_rate(IN_NOREPI),
            gcs_min=min(gcs_vals, default=None),
            creatinine_max=max(lab_vals(LAB_CREAT), default=None),
            # sofa.sql only scores 24h urine output when ~a full day was observed (uo_tm_24hr >= 22h)
            uo_24h=urine[sid] if sid in has_urine and observed_h >= 22 else None,
        )

        abx_times = [t for t, _, _ in abx[s]]
        culture_list = list(cultures[s].values())
        soi_time = suspected_infection(abx_times, [t for t, _, _ in culture_list])
        suspected = soi_time is not None and intime - timedelta(hours=48) <= soi_time <= day_end + timedelta(hours=24)
        abx_active = any(t <= day_end and (stop is None or stop >= intime) for t, stop, _ in abx[s])
        cultures_ordered = any(_in(t, intime - timedelta(hours=24), day_end) for t, _, _ in culture_list)
        qsofa = (int(bool(rr_vals) and max(rr_vals) >= 22) + int(bool(sbp_vals) and min(sbp_vals) <= 100)
                 + int(bool(gcs_vals) and min(gcs_vals) < 15))

        lactate = max(lab_vals(LAB_LACTATE), default=None)
        creat = max(lab_vals(LAB_CREAT), default=None)
        clinical_state = {
            "hours_from_icu_admit": 24,
            "sofa_score": comps["sofa"],
            "sofa_respiration": comps["respiration"], "sofa_coagulation": comps["coagulation"],
            "sofa_liver": comps["liver"], "sofa_cardiovascular": comps["cardiovascular"],
            "sofa_cns": comps["cns"], "sofa_renal": comps["renal"],
            "map": round(min(map_vals), 1) if map_vals else None,
            "gcs": int(min(gcs_vals)) if gcs_vals else None,
            "creatinine": creat, "lactate": lactate,
            "vasopressors_active": bool(vaso[sid]),
            "antibiotics_active": abx_active,
            "cultures_ordered": cultures_ordered,
            "qsofa": qsofa,
            "suspected_infection": suspected,
            "sepsis3": bool(suspected and comps["sofa"] >= 2),
        }

        # diagnoses -> app diseases, symptoms, and readable list
        dx = sorted(diag.get(st["hadm_id"], []))
        dx_date = (adm.get("admittime") or st["intime"])[:10]
        diseases, seen = [], set()
        symptoms, sepsis_coded = [], False
        for _, code, ver in dx:
            did = map_disease(code, ver)
            if did and did not in seen:
                seen.add(did)
                diseases.append({"disease_id": did, "diagnosed_on": dx_date})
            sepsis_coded = sepsis_coded or is_sepsis_code(code, ver)
            title = icd_titles.get((code, ver))
            if title and is_symptom_code(code, ver) and title not in symptoms:
                symptoms.append(title)
        top_dx = [icd_titles.get((c, v), f"ICD-{v} {c}") for _, c, v in dx[:5]]
        clinical_state["sepsis_icd_coded"] = sepsis_coded

        # display labs: first-day worst value with reference range and abnormal flag
        lab_out = []
        for item in DISPLAY_LABS:
            rows = [x for x in lb if x["_item"] == item and x["_v"] is not None]
            if not rows:
                continue
            pick = (min if item in (LAB_PLT, LAB_HGB) else max)(rows, key=lambda x: x["_v"])
            lo, hi = pick.get("ref_range_lower"), pick.get("ref_range_upper")
            lab_out.append({
                "name": lab_names.get(item, str(item)),
                "result_value": pick["value"] if pick["value"] not in ("", "___") else f"{pick['_v']:g}",
                "unit": pick.get("valueuom") or "",
                "normal_range": f"{lo}-{hi}" if lo and hi else "",
                "status": "abnormal" if pick.get("flag") == "abnormal" else "final",
                "date": pick["charttime"][:10],
            })

        los_h = (st["_out"] - intime).total_seconds() / 3600 if st["_out"] else None
        notes = (
            f"MIMIC-IV {st['first_careunit']} stay {sid}"
            + (f", {los_h / 24:.1f} days" if los_h else "")
            + f". Admission: {adm.get('admission_type', '?')} via {adm.get('admission_location', '?')}; "
            f"discharged to {adm.get('discharge_location') or 'unknown'}"
            + (" (died in hospital)" if adm.get("hospital_expire_flag") == "1" else "") + ". "
            f"First-24h SOFA {comps['sofa']}"
            + (f", lactate max {lactate}" if lactate is not None else "")
            + (", Sepsis-3 criteria met" if clinical_state["sepsis3"] else "") + ". "
            "Top diagnoses: " + "; ".join(top_dx) + "."
        )

        records.append({
            "mimic_subject_id": int(s),
            "mimic_hadm_id": int(st["hadm_id"]),
            "mimic_stay_id": int(sid),
            "display_name": f"MIMIC-IV subject {s}",
            "gender": pat.get("gender"),
            "anchor_age": int(pat["anchor_age"]) if pat.get("anchor_age") else None,
            "doctor_id": "DOC6" if suspected else "DOC9",
            "diseases": diseases,
            "drug_ids": sorted(drugs[s], key=lambda x: int(x[4:])),
            "procedure_ids": sorted(procedures[s] | ({PROC_BP_MONITORING} if map_vals or sbp_vals else set()),
                                    key=lambda x: int(x[4:])),
            "symptoms": symptoms[:8],
            "encounter": {"date": st["intime"][:10], "type": "icu", "notes": notes},
            "labs": lab_out,
            "clinical_state": clinical_state,
            "trends": build_trends(
                intime, st["_out"], trend_chart[sid], trend_lactate[s], trend_vaso[sid], abx[s], culture_list),
        })
    return records


def build_dataset(mimic_dir: Path, source: str, limit: int | None = None) -> dict:
    records = build_records(mimic_dir, limit)
    trends = {str(r["mimic_subject_id"]): r.pop("trends") for r in records}
    demo = source == "mimic_iv_demo"
    return {
        "dataset": source,
        "source": source,
        "version": "2.2" if demo else "local",
        "description": (
            "Patients derived from the MIMIC-IV Clinical Database Demo v2.2 (first ICU stay per patient, "
            "first-24h SOFA / Sepsis-3 per MIT-LCP mimic-code concepts)." if demo else
            "Patients derived from a local credentialed MIMIC-IV copy. DO NOT COMMIT OR SHARE."
        ),
        "license": (
            "Open Data Commons Open Database License v1.0 (ODbL). Johnson A, Bulgarelli L, Pollard T, Horng S, "
            "Celi LA, Mark R. MIMIC-IV Clinical Database Demo (v2.2). PhysioNet. https://doi.org/10.13026/dp1f-ex47"
            if demo else "PhysioNet Credentialed Health Data License 1.5.0"
        ),
        "records": records,
        "trends": trends,
    }


def trends_path(patients_path: Path) -> Path:
    """data/mimic_iv_demo_patients.json -> data/mimic_iv_demo_trends.json (same folder, same git rules)."""
    stem = patients_path.stem
    stem = stem[: -len("_patients")] if stem.endswith("_patients") else stem
    return patients_path.with_name(f"{stem}_trends.json")


def main():
    p = argparse.ArgumentParser(description="Convert MIMIC-IV CSVs into importer records (JSON).")
    p.add_argument("--mimic-dir", type=Path, default=DEMO_DIR, help="Folder containing hosp/ and icu/ (default: demo)")
    p.add_argument("--download-demo", action="store_true", help="Download the open MIMIC-IV demo first")
    p.add_argument("--full", action="store_true", help="Data is credentialed MIMIC-IV (tags source, git-ignored output)")
    p.add_argument("--out", type=Path, help="Output JSON path")
    p.add_argument("--limit", type=int, help="Only the first N patients")
    args = p.parse_args()

    if args.download_demo:
        download_demo(args.mimic_dir)
    source = "mimic_iv_full" if args.full else "mimic_iv_demo"
    out = args.out or (FULL_OUT if args.full else DEMO_OUT)
    data = build_dataset(args.mimic_dir, source, args.limit)
    trends = data.pop("trends")
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    # trends go to a sibling file: they are large and only the timeline view needs them
    tout = trends_path(out)
    with open(tout, "w", encoding="utf-8") as f:
        json.dump({"dataset": data["dataset"], "license": data["license"], "hours": TREND_HOURS,
                   "time_unit": "hours from ICU admission", "trends": trends}, f, separators=(",", ":"))
    print(f"wrote 72h trends to {tout}")
    recs = data["records"]
    print(f"wrote {len(recs)} patients to {out} "
          f"(Sepsis-3: {sum(r['clinical_state']['sepsis3'] for r in recs)}, "
          f"SOFA>=2: {sum(r['clinical_state']['sofa_score'] >= 2 for r in recs)})")


if __name__ == "__main__":
    main()
