"""
Tests for mimic_iv_to_records.py (MIMIC-IV -> importer records) and the importer's
handling of those records. Builds a tiny synthetic MIMIC-IV folder, so no download
or database is needed; run_query is monkeypatched.
"""
from __future__ import annotations

import csv
import gzip
import json
from datetime import datetime
from pathlib import Path

import pytest

import import_mimic_sample_patients as importer
import mimic_iv_to_records as conv


# ------------------------------------------------------------------ pure logic
class TestSofa:
    def _sofa(self, **kw):
        base = dict(pf_vent=None, pf_novent=None, platelet_min=None, bilirubin_max=None, map_min=None,
                    rate_dopamine=None, rate_dobutamine=None, rate_epinephrine=None,
                    rate_norepinephrine=None, gcs_min=None, creatinine_max=None, uo_24h=None)
        base.update(kw)
        return conv.sofa_components(**base)

    def test_all_missing_scores_zero_with_null_components(self):
        c = self._sofa()
        assert c["sofa"] == 0
        assert all(c[k] is None for k in ("respiration", "coagulation", "liver", "cardiovascular", "cns", "renal"))

    def test_component_thresholds_match_mimic_code(self):
        c = self._sofa(pf_vent=90, platelet_min=40, bilirubin_max=2.5, rate_norepinephrine=0.2,
                       gcs_min=8, creatinine_max=1.5)
        assert (c["respiration"], c["coagulation"], c["liver"], c["cardiovascular"], c["cns"], c["renal"]) == (4, 3, 2, 4, 3, 1)
        assert c["sofa"] == 17

    def test_unventilated_pf_ratio_caps_at_two(self):
        assert self._sofa(pf_novent=90)["respiration"] == 2

    def test_low_map_alone_is_cardio_one_and_low_urine_is_renal_four(self):
        c = self._sofa(map_min=60, creatinine_max=0.8, uo_24h=150)
        assert c["cardiovascular"] == 1
        assert c["renal"] == 4


class TestCodeMapping:
    @pytest.mark.parametrize("code,ver,expected", [
        ("I10", 10, "D1"), ("4019", 9, "D1"), ("E119", 10, "D2"), ("25000", 9, "D2"),
        ("25001", 9, None),  # ICD-9 type 1 diabetes
        ("J449", 10, "D8"), ("486", 9, "D6"), ("D649", 10, "D7"), ("Z87891", 10, None),
    ])
    def test_map_disease(self, code, ver, expected):
        assert conv.map_disease(code, ver) == expected

    def test_sepsis_and_symptom_codes(self):
        assert conv.is_sepsis_code("A419", 10) and conv.is_sepsis_code("99591", 9)
        assert conv.is_symptom_code("R0602", 10) and not conv.is_symptom_code("I10", 10)

    def test_map_drugs_to_app_catalogue(self):
        assert conv.map_drugs("Lisinopril") == ["DRUG1"]
        assert conv.map_drugs("Sertraline") == ["DRUG5", "DRUG13"]
        assert conv.map_drugs("Fluticasone-Salmeterol Diskus (250/50)") == ["DRUG11"]
        assert conv.map_drugs("Heparin") == []

    def test_antibiotic_filter(self):
        assert conv.is_antibiotic("Vancomycin", "IV", "MAIN")
        assert not conv.is_antibiotic("Erythromycin Ophth Oint", "BOTH EYES", "MAIN")
        assert not conv.is_antibiotic("Ciprofloxacin 0.3% Ophth Soln", "OU", "MAIN")
        assert not conv.is_antibiotic("Heparin", "IV", "MAIN")


def test_suspected_infection_windows():
    abx = [datetime(2150, 1, 2, 12)]
    assert conv.suspected_infection(abx, [datetime(2150, 1, 1, 0)]) == datetime(2150, 1, 1, 0)  # culture 36h before
    assert conv.suspected_infection(abx, [datetime(2150, 1, 3, 6)]) == datetime(2150, 1, 2, 12)  # culture 18h after
    assert conv.suspected_infection(abx, [datetime(2150, 1, 4, 0)]) is None                      # 36h after: too late
    assert conv.suspected_infection([], [datetime(2150, 1, 1)]) is None


# ------------------------------------------------------------------ end to end on a tiny dataset
def _write(root: Path, table: str, header: list[str], rows: list[list]):
    path = root / f"{table}.csv.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


@pytest.fixture
def mimic_dir(tmp_path):
    S, H, ST = "1", "11", "111"
    _write(tmp_path, "hosp/patients", ["subject_id", "gender", "anchor_age"], [[S, "M", 70]])
    _write(tmp_path, "hosp/admissions",
           ["subject_id", "hadm_id", "admittime", "admission_type", "admission_location", "discharge_location", "hospital_expire_flag"],
           [[S, H, "2150-01-01 08:00:00", "EW EMER.", "EMERGENCY ROOM", "HOME", "0"]])
    _write(tmp_path, "icu/icustays", ["subject_id", "hadm_id", "stay_id", "first_careunit", "intime", "outtime"],
           [[S, H, ST, "MICU", "2150-01-01 10:00:00", "2150-01-04 10:00:00"],
            [S, H, "222", "MICU", "2150-02-01 10:00:00", "2150-02-02 10:00:00"]])  # later stay ignored
    _write(tmp_path, "hosp/diagnoses_icd", ["subject_id", "hadm_id", "seq_num", "icd_code", "icd_version"],
           [[S, H, 1, "A419", 10], [S, H, 2, "I10", 10], [S, H, 3, "R0602", 10]])
    _write(tmp_path, "hosp/d_icd_diagnoses", ["icd_code", "icd_version", "long_title"],
           [["A419", 10, "Sepsis, unspecified organism"], ["I10", 10, "Essential hypertension"], ["R0602", 10, "Shortness of breath"]])
    _write(tmp_path, "hosp/d_labitems", ["itemid", "label"], [[50813, "Lactate"], [50912, "Creatinine"]])
    lab_h = ["subject_id", "hadm_id", "specimen_id", "itemid", "charttime", "value", "valuenum", "valueuom",
             "ref_range_lower", "ref_range_upper", "flag"]
    _write(tmp_path, "hosp/labevents", lab_h, [
        [S, H, 1, 50813, "2150-01-01 12:00:00", "4.5", "4.5", "mmol/L", "0.5", "2", "abnormal"],
        [S, H, 2, 50912, "2150-01-01 12:00:00", "2.4", "2.4", "mg/dL", "0.5", "1.2", "abnormal"],
        [S, H, 3, 50813, "2150-01-03 12:00:00", "9.9", "9.9", "mmol/L", "0.5", "2", "abnormal"],  # after day 1
    ])
    ch_h = ["subject_id", "hadm_id", "stay_id", "charttime", "itemid", "value", "valuenum"]
    _write(tmp_path, "icu/chartevents", ch_h, [
        [S, H, ST, "2150-01-01 11:00:00", 220052, "58", "58"],
        [S, H, ST, "2150-01-01 11:00:00", 220739, "3", "3"],
        [S, H, ST, "2150-01-01 11:00:00", 223900, "4", "4"],
        [S, H, ST, "2150-01-01 11:00:00", 223901, "6", "6"],
        [S, H, ST, "2150-01-01 11:00:00", 220210, "26", "26"],
        [S, H, ST, "2150-01-01 11:00:00", 220045, "124", "124"],    # heart rate (trends only)
        [S, H, ST, "2150-01-01 12:00:00", 223761, "102.2", "102.2"],  # temperature F -> 39.0 C
        [S, H, ST, "2150-01-01 12:00:00", 220277, "150", "150"],    # implausible SpO2 dropped
        [S, H, ST, "2150-01-02 10:00:00", 220052, "70", "70"],      # day 2 MAP: trend yes, SOFA no
        [S, H, ST, "2150-01-05 10:00:00", 220052, "80", "80"],      # after the 72 h window
    ])
    _write(tmp_path, "icu/inputevents", ["subject_id", "hadm_id", "stay_id", "starttime", "endtime", "itemid", "rate", "rateuom"],
           [[S, H, ST, "2150-01-01 13:00:00", "2150-01-01 20:00:00", 221906, "0.05", "mcg/kg/min"]])
    _write(tmp_path, "icu/outputevents", ["subject_id", "hadm_id", "stay_id", "charttime", "itemid", "value"],
           [[S, H, ST, "2150-01-01 18:00:00", 226559, "900"]])
    _write(tmp_path, "hosp/prescriptions", ["subject_id", "hadm_id", "starttime", "stoptime", "drug_type", "drug", "route"],
           [[S, H, "2150-01-01 14:00:00", "2150-01-05 14:00:00", "MAIN", "Piperacillin-Tazobactam", "IV"]])
    _write(tmp_path, "hosp/microbiologyevents",
           ["subject_id", "hadm_id", "micro_specimen_id", "chartdate", "charttime", "spec_type_desc", "org_itemid", "org_name"],
           [[S, H, 7, "2150-01-01 00:00:00", "2150-01-01 11:30:00", "BLOOD CULTURE", "80002", "ESCHERICHIA COLI"]])
    return tmp_path


def test_build_records_end_to_end(mimic_dir):
    data = conv.build_dataset(mimic_dir, "mimic_iv_demo")
    assert data["source"] == "mimic_iv_demo" and "ODbL" in data["license"]
    (rec,) = data["records"]
    assert rec["mimic_subject_id"] == 1 and rec["mimic_stay_id"] == 111
    assert rec["diseases"] == [{"disease_id": "D1", "diagnosed_on": "2150-01-01"}]
    assert rec["symptoms"] == ["Shortness of breath"]
    assert rec["doctor_id"] == "DOC6"

    cs = rec["clinical_state"]
    assert cs["lactate"] == 4.5          # day-3 lactate excluded
    assert cs["map"] == 58 and cs["gcs"] == 13
    # cardio 3 (norepi <= 0.1), cns 1 (GCS 13), renal 2 (creat 2.4, UO 900 ml)
    assert (cs["sofa_cardiovascular"], cs["sofa_cns"], cs["sofa_renal"]) == (3, 1, 2)
    assert cs["sofa_score"] == 6
    assert cs["vasopressors_active"] and cs["antibiotics_active"] and cs["cultures_ordered"]
    assert cs["suspected_infection"] and cs["sepsis3"] and cs["sepsis_icd_coded"]
    assert cs["qsofa"] == 2              # RR >= 22 and GCS < 15; no SBP charted
    assert "Sepsis, unspecified organism" in rec["encounter"]["notes"]
    assert {l["name"] for l in rec["labs"]} == {"Lactate", "Creatinine"}
    assert rec["drug_ids"] == [] and rec["procedure_ids"] == ["PROC1"]  # pip-tazo is not in the app catalogue
    assert "trends" not in rec  # trends travel in their own file


def test_build_trends_end_to_end(mimic_dir):
    tr = conv.build_dataset(mimic_dir, "mimic_iv_demo")["trends"]["1"]
    assert tr["window_h"] == [-6.0, 72]
    assert tr["vitals"]["map"] == [[1.0, 58.0], [24.0, 70.0]]
    assert tr["vitals"]["hr"] == [[1.0, 124.0]]
    assert tr["vitals"]["temp"] == [[2.0, 39.0]]
    assert tr["vitals"]["spo2"] == []
    assert tr["lactate"] == [[2.0, 4.5], [50.0, 9.9]]  # day-3 lactate is in the 72 h trend
    assert tr["vasopressors"] == [{"drug": "Norepinephrine", "start_h": 3.0, "end_h": 10.0,
                                   "rate": 0.05, "rate_unit": "mcg/kg/min"}]
    assert tr["antibiotics"] == [{"drug": "Piperacillin-tazobactam", "start_h": 4.0, "end_h": 72}]
    assert tr["cultures"] == [{"h": 1.5, "specimen": "BLOOD CULTURE", "positive": True}]


def test_trend_window_ends_with_short_icu_stay():
    t0 = datetime(2150, 1, 1, 10)
    tr = conv.build_trends(t0, datetime(2150, 1, 1, 22), [(datetime(2150, 1, 2, 10), 220045, 90.0)],
                           [], [], [(datetime(2150, 1, 1, 4), None, "CeftriaXONE")], [])
    assert tr["window_h"] == [-6.0, 12.0] and tr["vitals"]["hr"] == []
    assert tr["antibiotics"] == [{"drug": "Ceftriaxone", "start_h": -6.0, "end_h": 12.0}]


def test_trends_path():
    assert conv.trends_path(Path("data/mimic_iv_full_patients.json")) == Path("data/mimic_iv_full_trends.json")


def test_committed_trends_cover_demo_patients_and_reach_the_api(monkeypatch):
    import icu_trends
    if not Path(conv.DEMO_TRENDS).is_file():
        pytest.skip("demo trends not generated")
    recs = json.loads(Path(conv.DEMO_OUT).read_text())["records"]
    assert all(icu_trends.get_icu_trends(r["mimic_subject_id"]) for r in recs)
    assert icu_trends.get_icu_trends(None) is None and icu_trends.get_icu_trends("x") is None

    pytest.importorskip("httpx")  # needed by FastAPI's TestClient
    import demo_graph_store as dgs
    monkeypatch.setattr(dgs, "_STORE", dgs.DemoGraphStore("all"))
    import api_server
    from fastapi.testclient import TestClient
    monkeypatch.setattr(api_server, "get_patient_timeline_data", dgs._STORE.get_patient_timeline_data)
    client = TestClient(api_server.app)
    body = client.get("/patient-timeline/P21").json()
    assert body["icu_trends"]["vitals"]["map"] and body["icu_trends"]["dataset"] == "mimic_iv_demo"
    assert client.get("/patient-timeline/P1").json()["icu_trends"] is None  # synthetic patient


def test_committed_demo_file_is_importable():
    path = Path(conv.DEMO_OUT)
    if not path.is_file():
        pytest.skip("demo records not generated")
    data = json.loads(path.read_text())
    assert data["source"] == "mimic_iv_demo"
    assert len(data["records"]) == 100
    assert len({r["mimic_subject_id"] for r in data["records"]}) == 100
    allowed_diseases = {f"D{i}" for i in range(1, 9)}
    for r in data["records"]:
        assert {d["disease_id"] for d in r["diseases"]} <= allowed_diseases
        assert set(r["clinical_state"]) <= set(importer.CLINICAL_STATE_KEYS)
        assert set(r["drug_ids"]) <= set(conv.DRUG_TERMS)


def test_demo_store_patient_sets(monkeypatch):
    import demo_graph_store as dgs

    monkeypatch.delenv("DEMO_PATIENTS", raising=False)
    store = dgs.DemoGraphStore()                       # default: real MIMIC-IV patients only
    assert len(store.patients) == 100 and not store.has_synthetic_patients
    assert min(store.patients, key=lambda p: int(p[1:])) == "P21"
    assert store.get_patient_clinical_state("P21")["sofa_score"] is not None

    assert len(dgs.DemoGraphStore("synthetic").patients) == 20
    assert len(dgs.DemoGraphStore("all").patients) == 120
    assert dgs.DemoGraphStore("all").patients["P21"]["name"] == store.patients["P21"]["name"]


def test_temporary_demo_store_restores(monkeypatch):
    import demo_graph_store as dgs

    original = dgs.get_demo_store()
    with dgs.temporary_demo_store("all") as tmp:
        assert dgs.get_demo_store() is tmp and tmp.has_synthetic_patients
    assert dgs.get_demo_store() is original


def test_demo_mode_auto_enabled_without_neo4j(monkeypatch):
    import importlib
    import neo4j_config

    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: None, raising=False)
    try:
        monkeypatch.delenv("USE_GRAPH_DEMO", raising=False)
        monkeypatch.setenv("NEO4J_PASSWORD", "")
        assert importlib.reload(neo4j_config).USE_GRAPH_DEMO is True
        monkeypatch.setenv("NEO4J_PASSWORD", "secret")
        assert importlib.reload(neo4j_config).USE_GRAPH_DEMO is False
        monkeypatch.setenv("USE_GRAPH_DEMO", "1")
        assert importlib.reload(neo4j_config).USE_GRAPH_DEMO is True
        monkeypatch.setenv("USE_GRAPH_DEMO", "0")
        monkeypatch.setenv("NEO4J_PASSWORD", "")
        assert importlib.reload(neo4j_config).USE_GRAPH_DEMO is False
    finally:
        monkeypatch.setenv("USE_GRAPH_DEMO", "")
        importlib.reload(neo4j_config)
