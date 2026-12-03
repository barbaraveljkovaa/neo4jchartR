"""Tests for mimic_ecg.py (WFDB parsing, intervals, choice of ECG) and the committed ECG file."""
from __future__ import annotations

import json
import struct
from datetime import datetime
from pathlib import Path

import pytest

import mimic_ecg as me

HEA = """40689238 2 500 4 08:44:00 23/07/2180
40689238.dat 16 200.0(0)/mV 16 0 -31 9616 0 I
40689238.dat 16 200.0(10)/mV 16 0 2 35318 0 II
# <subject_id>: 10000032
"""


def test_header_and_format16_signals():
    h = me.parse_header(HEA)
    assert h["fs"] == 500 and h["n"] == 4 and [s["name"] for s in h["signals"]] == ["I", "II"]
    dat = struct.pack("<8h", 200, 210, -200, 10, 0, 410, -32768, 10)
    sig = me.read_signals(h, dat)
    assert sig["I"][:3] == [1000.0, -1000.0, 0.0]          # 200 adu at 200 adu/mV = 1 mV
    assert sig["II"][:3] == [1000.0, 0.0, 2000.0]           # baseline 10 removed
    assert sig["I"][3] != sig["I"][3]                        # -32768 = missing -> NaN


def test_resample_and_delta_round_trip():
    assert me.resample([1, 3, 5, 7], 500, 250) == [2, 6]
    x = [0.0, 12.4, -3.6, 100.0]
    assert me.delta_decode(me.delta_encode(x)) == [0, 12, -4, 100]


def test_intervals_from_fiducial_points():
    iv = me.intervals({"rr_interval": "722", "p_onset": "40", "qrs_onset": "162", "qrs_end": "246",
                       "t_end": "504", "p_axis": "77", "qrs_axis": "75", "t_axis": "29999"})
    assert iv["heart_rate"] == 83 and iv["pr_ms"] == 122 and iv["qrs_ms"] == 84 and iv["qt_ms"] == 342
    assert iv["qtc_ms"] == 402 and iv["qrs_axis"] == 75 and iv["t_axis"] is None


def test_choose_ecg_closest_to_icu_admission():
    admit = {"1": datetime(2150, 1, 1, 10)}
    recs = [{"subject_id": "1", "study_id": "a", "ecg_time": "2149-12-20 10:00:00"},
            {"subject_id": "1", "study_id": "b", "ecg_time": "2150-01-01 12:30:00"},
            {"subject_id": "2", "study_id": "c", "ecg_time": "2150-01-01 10:00:00"}]
    out = me.choose_ecgs(recs, admit)
    assert list(out) == ["1"] and out["1"]["study_id"] == "b"
    assert out["1"]["hours_from_icu_admit"] == 2.5 and out["1"]["ecgs_on_file"] == 2


def test_committed_ecg_file():
    if not me.OUT.is_file():
        pytest.skip("ECG file not generated")
    data = json.loads(me.OUT.read_text())
    assert "ODbL" in data["license"] and len(data["ecgs"]) >= 80
    e = next(iter(data["ecgs"].values()))
    assert set(e["leads"]) == {n for row in me.LAYOUT for n in row}
    assert all(len(v) == 625 for v in e["leads"].values()) and len(e["rhythm"]) == 2500
    import icu_trends
    assert icu_trends.get_ecg(next(iter(data["ecgs"]))) is not None and icu_trends.get_ecg(None) is None
