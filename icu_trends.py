"""
Real bedside trends (vital signs, lactate, vasopressors, antibiotics, cultures) for MIMIC-IV patients.

mimic_iv_to_records.py writes them next to the patient file, keyed by MIMIC subject_id:
  data/mimic_iv_demo_trends.json   open demo (committed)
  data/mimic_iv_full_trends.json   credentialed MIMIC-IV (git-ignored, local only)
Times are hours from ICU admission. Patients without a MIMIC subject_id have no trends.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent / "data"
TREND_FILES = ("mimic_iv_full_trends.json", "mimic_iv_demo_trends.json")


@lru_cache(maxsize=1)
def _all_trends() -> dict[str, dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for name in reversed(TREND_FILES):  # full data wins over the demo for the same subject
        path = DATA_DIR / name
        if not path.is_file():
            continue
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        for sid, trend in (data.get("trends") or {}).items():
            merged[str(sid)] = {**trend, "dataset": data.get("dataset"), "license": data.get("license")}
    return merged


def get_icu_trends(mimic_subject_id: Any) -> dict[str, Any] | None:
    if mimic_subject_id in (None, ""):
        return None
    try:
        key = str(int(mimic_subject_id))
    except (TypeError, ValueError):
        return None
    return _all_trends().get(key)


ECG_FILES = ("mimic_iv_full_ecg.json", "mimic_iv_demo_ecg.json")


@lru_cache(maxsize=1)
def _all_ecgs() -> dict[str, dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for name in reversed(ECG_FILES):
        path = DATA_DIR / name
        if not path.is_file():
            continue
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        for sid, ecg in (data.get("ecgs") or {}).items():
            merged[str(sid)] = {**ecg, "dataset": data.get("dataset"), "license": data.get("license"),
                                "note": data.get("note")}
    return merged


def get_ecg(mimic_subject_id: Any) -> dict[str, Any] | None:
    """The 12-lead ECG closest to ICU admission (MIMIC-IV-ECG, written by mimic_ecg.py), or None."""
    try:
        key = str(int(mimic_subject_id))
    except (TypeError, ValueError):
        return None
    return _all_ecgs().get(key)
