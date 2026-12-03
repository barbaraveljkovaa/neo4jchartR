"""
Attach a real 12-lead ECG to each MIMIC-IV patient, from MIMIC-IV-ECG v1.0 (open access, ODbL).

MIMIC-IV-ECG uses the same subject_id and the same date shift as MIMIC-IV, so an ECG's time can be
placed on the ICU timeline. For each patient this picks the ECG recorded closest to ICU admission,
downloads its WFDB record (10 s, 12 leads, 500 Hz) and keeps:
  - the standard printout: four 2.5 s columns (I/II/III, aVR/aVL/aVF, V1-V3, V4-V6) plus a 10 s
    lead II rhythm strip, resampled to 250 Hz and stored in microvolts, delta-encoded;
  - the ECG cart's machine read (report lines) and intervals: heart rate, PR, QRS, QT and QTc
    (Bazett), and the P/QRS/T axes.
Machine reads are unconfirmed computer interpretations, as on any ECG printout.

Usage:
  python mimic_ecg.py --download-metadata          # record_list.csv + machine_measurements.csv (~250 MB, cached)
  python mimic_ecg.py                              # -> data/mimic_iv_demo_ecg.json
Citation: Gow B, et al. MIMIC-IV-ECG: Diagnostic Electrocardiogram Matched Subset (version 1.0).
PhysioNet (2023). https://doi.org/10.13026/4nqg-sb35
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import struct
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ECG_URL = "https://physionet.org/files/mimic-iv-ecg/1.0"
CACHE = ROOT / "data" / "mimic-iv-ecg"            # git-ignored download cache
PATIENTS = ROOT / "data" / "mimic_iv_demo_patients.json"
TRENDS = ROOT / "data" / "mimic_iv_demo_trends.json"
OUT = ROOT / "data" / "mimic_iv_demo_ecg.json"
LICENSE = ("Open Data Commons Open Database License v1.0 (ODbL). Gow B, Pollard T, Nathanson LA, Johnson A, Moody B, "
           "Fernandes C, Greenbaum N, Waks JW, Eslami P, Carbonati T, Chaudhari A, Herbst E, Moukheiber D, Berkowitz S, "
           "Mark R, Horng S. MIMIC-IV-ECG: Diagnostic Electrocardiogram Matched Subset (version 1.0). PhysioNet (2023). "
           "https://doi.org/10.13026/4nqg-sb35")
LAYOUT = [["I", "aVR", "V1", "V4"], ["II", "aVL", "V2", "V5"], ["III", "aVF", "V3", "V6"]]
OUT_FS = 250
MISSING = 29999                                   # machine_measurements uses 29999 for "not measured"


def _fetch(url: str, dest: Path) -> Path:
    if not dest.is_file():
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        with urllib.request.urlopen(url, timeout=600) as r, open(tmp, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
        tmp.rename(dest)
    return dest


def parse_header(text: str) -> dict:
    lines = [l for l in text.splitlines() if l.strip() and not l.startswith("#")]
    rec = lines[0].split()
    n_sig, fs, n_samp = int(rec[1]), float(rec[2]), int(rec[3])
    sigs = []
    for l in lines[1:1 + n_sig]:
        p = l.split()
        if p[1] != "16":
            raise ValueError(f"unsupported WFDB format {p[1]}")
        gain = float(p[2].split("(")[0].split("/")[0])
        baseline = int(p[2].split("(")[1].split(")")[0]) if "(" in p[2] else 0
        sigs.append({"name": p[-1], "gain": gain or 200.0, "baseline": baseline})
    return {"fs": fs, "n": n_samp, "signals": sigs}


def read_signals(header: dict, dat: bytes) -> dict[str, list[float]]:
    """Format 16: interleaved little-endian int16 samples. Returns microvolts per lead."""
    n_sig = len(header["signals"])
    count = min(header["n"], len(dat) // (2 * n_sig))
    raw = struct.unpack(f"<{count * n_sig}h", dat[: count * n_sig * 2])
    out = {}
    for i, s in enumerate(header["signals"]):
        col = raw[i::n_sig]
        out[s["name"]] = [((v - s["baseline"]) / s["gain"]) * 1000 if v != -32768 else float("nan") for v in col]
    return out


def resample(x: list[float], fs_in: float, fs_out: float) -> list[float]:
    """Average blocks when the ratio is whole (500 -> 250 Hz), else nearest sample."""
    ratio = fs_in / fs_out
    if abs(ratio - round(ratio)) < 1e-9 and ratio >= 1:
        k = int(round(ratio))
        return [sum(x[i:i + k]) / k for i in range(0, len(x) - k + 1, k)]
    return [x[min(len(x) - 1, int(i * ratio))] for i in range(int(len(x) / ratio))]


def delta_encode(x: list[float]) -> list[int]:
    out, prev = [], 0
    for v in x:
        iv = 0 if math.isnan(v) else int(round(v))
        out.append(iv - prev)
        prev = iv
    return out


def delta_decode(d: list[int]) -> list[int]:
    out, acc = [], 0
    for v in d:
        acc += v
        out.append(acc)
    return out


def _num(v: str) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f >= MISSING or f < 0 else f


def intervals(m: dict) -> dict:
    """Intervals from the cart's fiducial points (ms from the record start)."""
    rr = _num(m.get("rr_interval"))
    p_on, qrs_on, qrs_end, t_end = (_num(m.get(k)) for k in ("p_onset", "qrs_onset", "qrs_end", "t_end"))
    qt = t_end - qrs_on if t_end is not None and qrs_on is not None and t_end > qrs_on else None
    out = {
        "heart_rate": round(60000 / rr) if rr else None,
        "rr_ms": rr,
        "pr_ms": qrs_on - p_on if p_on is not None and qrs_on is not None and qrs_on > p_on else None,
        "qrs_ms": qrs_end - qrs_on if qrs_end is not None and qrs_on is not None and qrs_end > qrs_on else None,
        "qt_ms": qt,
        "qtc_ms": round(qt / math.sqrt(rr / 1000)) if qt and rr else None,
    }
    for k in ("p_axis", "qrs_axis", "t_axis"):
        v = m.get(k)
        try:
            out[k] = int(float(v)) if v not in (None, "") and abs(float(v)) < MISSING else None
        except ValueError:
            out[k] = None
    return out


def _ts(s: str) -> datetime:
    return datetime.fromisoformat(s.strip())


def choose_ecgs(records: list[dict], icu_admit: dict[str, datetime]) -> dict[str, dict]:
    """The ECG closest in time to each subject's ICU admission, plus how many the subject has."""
    best: dict[str, dict] = {}
    counts: dict[str, int] = {}
    for r in records:
        s = r["subject_id"]
        if s not in icu_admit:
            continue
        counts[s] = counts.get(s, 0) + 1
        dh = (_ts(r["ecg_time"]) - icu_admit[s]).total_seconds() / 3600
        if s not in best or abs(dh) < abs(best[s]["hours_from_icu_admit"]):
            best[s] = {**r, "hours_from_icu_admit": round(dh, 2)}
    for s in best:
        best[s]["ecgs_on_file"] = counts[s]
    return best


def build(cache: Path = CACHE, limit: int | None = None) -> dict:
    trends = json.loads(TRENDS.read_text())["trends"]
    subjects = [str(r["mimic_subject_id"]) for r in json.loads(PATIENTS.read_text())["records"]][: limit or None]
    admit = {s: _ts(trends[s]["icu_admit"]) for s in subjects if s in trends}
    with open(cache / "record_list.csv", newline="") as f:
        recs = [r for r in csv.DictReader(f) if r["subject_id"] in admit]
    chosen = choose_ecgs(recs, admit)
    wanted = {c["study_id"] for c in chosen.values()}
    meas = {}
    with open(cache / "machine_measurements.csv", newline="") as f:
        for r in csv.DictReader(f):
            if r["study_id"] in wanted:
                meas[r["study_id"]] = r
    out = {}
    for s, c in sorted(chosen.items(), key=lambda kv: int(kv[0])):
        base = f"{ECG_URL}/{c['path']}"
        local = cache / c["path"]
        hea = parse_header(_fetch(base + ".hea", local.with_suffix(".hea")).read_text())
        sig = read_signals(hea, _fetch(base + ".dat", local.with_suffix(".dat")).read_bytes())
        fs = hea["fs"]
        col = int(2.5 * fs)
        leads = {}
        for row in LAYOUT:
            for j, name in enumerate(row):
                if name in sig:
                    leads[name] = delta_encode(resample(sig[name][j * col:(j + 1) * col], fs, OUT_FS))
        m = meas.get(c["study_id"], {})
        report = [m[k].strip() for k in sorted((k for k in m if k.startswith("report_")), key=lambda k: int(k[7:]))
                  if m.get(k) and m[k].strip()]
        out[s] = {
            "study_id": int(c["study_id"]), "ecg_time": c["ecg_time"],
            "hours_from_icu_admit": c["hours_from_icu_admit"], "ecgs_on_file": c["ecgs_on_file"],
            "fs": OUT_FS, "units": "uV", "encoding": "delta",
            "layout": LAYOUT, "column_seconds": 2.5,
            "leads": leads, "rhythm_lead": "II",
            "rhythm": delta_encode(resample(sig.get("II", []), fs, OUT_FS)),
            "machine_read": report, "intervals": intervals(m),
        }
    return {"dataset": "mimic_iv_ecg", "version": "1.0", "license": LICENSE,
            "note": "Machine reads are unconfirmed computer interpretations.", "ecgs": out}


def main() -> None:
    ap = argparse.ArgumentParser(description="Attach the closest MIMIC-IV-ECG record to each demo patient.")
    ap.add_argument("--download-metadata", action="store_true", help="fetch record_list.csv and machine_measurements.csv")
    ap.add_argument("--cache", type=Path, default=CACHE, help="download cache (git-ignored)")
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--limit", type=int)
    args = ap.parse_args()
    if args.download_metadata:
        for name in ("record_list.csv", "machine_measurements.csv"):
            _fetch(f"{ECG_URL}/{name}", args.cache / name)
    data = build(args.cache, args.limit)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(data, f, separators=(",", ":"))
    near = sum(abs(e["hours_from_icu_admit"]) <= 72 for e in data["ecgs"].values())
    print(f"wrote {len(data['ecgs'])} ECGs to {args.out} ({near} within 72 h of ICU admission)")


if __name__ == "__main__":
    main()
