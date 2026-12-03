"""
Context-format benchmark: does graph-shaped context help an LLM beyond keeping facts grouped?

The same facts about the same patients are written into the prompt in five formats:

  graph   Cypher-style nodes and relationships, as the app's graph arm gives them
  json    nested JSON, one object per patient (diagnoses, medications, ... grouped under it)
  fhir    a FHIR R4 Bundle (Patient, Condition, MedicationRequest, Procedure, Observation, PlanDefinition)
  table   two CSV tables: one row per patient-condition (with that patient's treatments), plus protocols
  flat    one attribute per line, shuffled across patients: the old WITH_FLAT_DATA lower bound

Fairness rules (each is checked or enforced in code):
  - Identical facts: every format is parsed back into a fact set, and the sets must be equal.
  - No format pre-computes an answer: protocol knowledge (diagnosis -> recommended drug) is given
    separately from patient data in every format, so the patient-to-protocol join is always the
    model's job. No alerts or compliance verdicts are included.
  - Identical instructions in every arm; only one sentence naming the format differs. No arm is told
    not to connect facts.
  - Scoring is format-neutral: each answer is a set of patients / drugs / diagnoses / shared items,
    compared with the exact answer computed from the facts (precision, recall, F1, exact match).
    No points for graph vocabulary.
  - Same patients and same patient order in every format for a given question.

Seven question types, from single-patient lookup to cross-patient and path questions. Results go to
data/context_format_results.json; every model call is cached in data/context_format_runs.jsonl so a
run can resume and be audited.

Usage:
  OPENAI_API_KEY=... python context_format_benchmark.py                 # default: 2 models x 7 types x 8 items x 5 formats
  python context_format_benchmark.py --models gpt-4o-mini --items 3     # quick run
  python context_format_benchmark.py --summarize                        # recompute stats from the cache only
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import os
import random
import re
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
RESULTS = ROOT / "data" / "context_format_results.json"
RUNS = ROOT / "data" / "context_format_runs.jsonl"
FORMATS = ["graph", "json", "fhir", "table", "flat"]
FORMAT_NAMES = {
    "graph": "a property graph written as Cypher-style nodes and relationships",
    "json": "nested JSON with one object per patient",
    "fhir": "a FHIR R4 Bundle in JSON",
    "table": "two CSV tables",
    "flat": "a list of attribute lines, one fact per line",
}
DEFAULT_MODELS = ["gpt-4o-mini", "gpt-4.1-mini"]
STATE_FIELDS = [("map", "MAP (mmHg)"), ("lactate", "lactate (mmol/L)"), ("creatinine", "creatinine (mg/dL)"),
                ("sofa_score", "SOFA score"), ("vasopressors_active", "on vasopressors"),
                ("antibiotics_active", "on antibiotics")]
SAMPLE_SIZE = 15                 # patients per context in the first run; --patients adds larger contexts
BLOCK = 8                        # questions are drawn in blocks of 8 per type, so adding more keeps the earlier ones

SYSTEM_PROMPT = (
    "You are a clinical data assistant. Answer the question using only the patient data provided. "
    "Clinical protocols in the data list the recommended drug and procedure for each diagnosis. "
    "Reply with a JSON object {\"answer\": [...]} whose list holds only the requested items: patient ids "
    "exactly as written (e.g. \"P28\"), or drug, diagnosis, procedure or doctor names exactly as written in "
    "the data. Use an empty list if nothing matches. Do not add explanations."
)


# ------------------------------------------------------------------ canonical facts
def load_facts(store=None) -> dict[str, Any]:
    """Patients and protocols as plain values, from the demo store (MIMIC-IV demo patients)."""
    from demo_graph_store import DISEASES, DOCTORS, DRUGS, PROCEDURES, PROTOCOLS
    if store is None:
        from graph_demo_data import get_demo_store
        store = get_demo_store()
    patients = {}
    for pid, p in store.patients.items():
        doc = DOCTORS.get(p.get("doctor_id") or "")
        cs = p.get("clinical_state") or {}
        patients[pid] = {
            "id": pid, "age": p.get("age"), "sex": p.get("sex"),
            "doctor": {"name": doc["name"], "specialty": doc["specialty"]} if doc else None,
            "diagnoses": sorted({d["name"] for d in p["diseases"]}),
            "medications": sorted({DRUGS[x] for x in p.get("drug_ids") or [] if x in DRUGS}),
            "procedures": sorted({PROCEDURES[x] for x in p.get("procedure_ids") or [] if x in PROCEDURES}),
            "state": {k: cs.get(k) for k, _ in STATE_FIELDS if cs.get(k) is not None},
        }
    protocols = [{"diagnosis": DISEASES[pr["disease_id"]]["name"], "recommended_drug": DRUGS[pr["drug_id"]],
                  "recommended_procedure": PROCEDURES[pr["procedure_id"]]} for pr in PROTOCOLS]
    names = {"diagnosis": {d["name"] for d in DISEASES.values()}, "drug": set(DRUGS.values()),
             "procedure": set(PROCEDURES.values()), "doctor": {d["name"] for d in DOCTORS.values()}}
    return {"patients": patients, "protocols": protocols, "names": names}


def fact_set(patients: list[dict], protocols: list[dict]) -> set[tuple]:
    out = set()
    for pr in protocols:
        out.add(("protocol", pr["diagnosis"], pr["recommended_drug"], pr["recommended_procedure"]))
    for p in patients:
        pid = p["id"]
        out.add((pid, "age", str(p["age"])))
        out.add((pid, "sex", str(p["sex"])))
        if p["doctor"]:
            out.add((pid, "doctor", p["doctor"]["name"]))
            out.add(("doctor", p["doctor"]["name"], p["doctor"]["specialty"]))
        out |= {(pid, "diagnosis", x) for x in p["diagnoses"]}
        out |= {(pid, "medication", x) for x in p["medications"]}
        out |= {(pid, "procedure", x) for x in p["procedures"]}
        out |= {(pid, k, _fmt_val(v)) for k, v in p["state"].items()}
    return out


def _fmt_val(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


# ------------------------------------------------------------------ the five formats
def to_graph(patients: list[dict], protocols: list[dict], seed: int) -> str:
    q = lambda s: json.dumps(s)
    lines = ["// Protocols"]
    for pr in protocols:
        lines.append(f"(Disease {{name:{q(pr['diagnosis'])}}})-[:RECOMMENDED_DRUG]->(Drug {{name:{q(pr['recommended_drug'])}}})")
        lines.append(f"(Disease {{name:{q(pr['diagnosis'])}}})-[:RECOMMENDED_PROCEDURE]->(Procedure {{name:{q(pr['recommended_procedure'])}}})")
    lines.append("// Patients")
    for p in patients:
        pn = f"(Patient {{id:{q(p['id'])}, age:{p['age']}, sex:{q(p['sex'])}}})"
        if p["doctor"]:
            lines.append(f"{pn}-[:VISITS]->(Doctor {{name:{q(p['doctor']['name'])}, specialty:{q(p['doctor']['specialty'])}}})")
        else:
            lines.append(pn)
        ref = f"(Patient {{id:{q(p['id'])}}})"
        lines += [f"{ref}-[:HAS_DISEASE]->(Disease {{name:{q(x)}}})" for x in p["diagnoses"]]
        lines += [f"{ref}-[:TREATED_WITH]->(Drug {{name:{q(x)}}})" for x in p["medications"]]
        lines += [f"{ref}-[:HAD_PROCEDURE]->(Procedure {{name:{q(x)}}})" for x in p["procedures"]]
        if p["state"]:
            props = ", ".join(f"{k}:{_fmt_val(v)}" for k, v in p["state"].items())
            lines.append(f"{ref}-[:HAS_CLINICAL_STATE]->(ClinicalState {{{props}}})")
    return "\n".join(lines)


def to_json(patients: list[dict], protocols: list[dict], seed: int) -> str:
    return json.dumps({"protocols": protocols, "patients": [
        {"id": p["id"], "age": p["age"], "sex": p["sex"], "doctor": p["doctor"], "diagnoses": p["diagnoses"],
         "medications": p["medications"], "procedures": p["procedures"], "clinical_state": p["state"]}
        for p in patients]}, separators=(",", ":"))


LOCAL = "urn:careview:local"
STATE_CODES = {"map": ("http://loinc.org", "8478-0", "Mean blood pressure", "mm[Hg]"),
               "lactate": ("http://loinc.org", "2524-7", "Lactate", "mmol/L"),
               "creatinine": ("http://loinc.org", "2160-0", "Creatinine", "mg/dL"),
               "sofa_score": (LOCAL, "sofa", "SOFA score", None),
               "vasopressors_active": (LOCAL, "vasopressors-active", "On vasopressors", None),
               "antibiotics_active": (LOCAL, "antibiotics-active", "On antibiotics", None)}


def to_fhir(patients: list[dict], protocols: list[dict], seed: int) -> str:
    cc = lambda text: {"text": text}
    entries = []
    for i, pr in enumerate(protocols):
        entries.append({"resourceType": "PlanDefinition", "id": f"protocol-{i + 1}", "status": "active",
                        "title": f"{pr['diagnosis']} protocol", "topic": [cc(pr["diagnosis"])],
                        "action": [{"title": "recommended drug", "code": [cc(pr["recommended_drug"])]},
                                   {"title": "recommended procedure", "code": [cc(pr["recommended_procedure"])]}]})
    docs = {}
    for p in patients:
        if p["doctor"] and p["doctor"]["name"] not in docs:
            docs[p["doctor"]["name"]] = f"practitioner-{len(docs) + 1}"
            entries.append({"resourceType": "Practitioner", "id": docs[p["doctor"]["name"]],
                            "name": [{"text": p["doctor"]["name"]}],
                            "qualification": [{"code": cc(p["doctor"]["specialty"])}]})
    for p in patients:
        pid, ref = p["id"], {"reference": f"Patient/{p['id']}"}
        pat = {"resourceType": "Patient", "id": pid, "gender": p["sex"],
               "extension": [{"url": f"{LOCAL}/age", "valueInteger": p["age"]}]}
        if p["doctor"]:
            pat["generalPractitioner"] = [{"reference": f"Practitioner/{docs[p['doctor']['name']]}"}]
        entries.append(pat)
        for j, x in enumerate(p["diagnoses"]):
            entries.append({"resourceType": "Condition", "id": f"{pid}-c{j + 1}", "subject": ref, "code": cc(x)})
        for j, x in enumerate(p["medications"]):
            entries.append({"resourceType": "MedicationRequest", "id": f"{pid}-m{j + 1}", "status": "active",
                            "intent": "order", "subject": ref, "medicationCodeableConcept": cc(x)})
        for j, x in enumerate(p["procedures"]):
            entries.append({"resourceType": "Procedure", "id": f"{pid}-p{j + 1}", "status": "completed",
                            "subject": ref, "code": cc(x)})
        for k, v in p["state"].items():
            system, code, display, unit = STATE_CODES[k]
            obs = {"resourceType": "Observation", "id": f"{pid}-{code}", "status": "final", "subject": ref,
                   "code": {"coding": [{"system": system, "code": code, "display": display}]}}
            if isinstance(v, bool):
                obs["valueBoolean"] = v
            else:
                obs["valueQuantity"] = {"value": v, **({"unit": unit} if unit else {})}
            entries.append(obs)
    return json.dumps({"resourceType": "Bundle", "type": "collection",
                       "entry": [{"resource": r} for r in entries]}, separators=(",", ":"))


TABLE_STATE = [k for k, _ in STATE_FIELDS]


def to_table(patients: list[dict], protocols: list[dict], seed: int) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    buf.write("Table 1: protocols\n")
    w.writerow(["diagnosis", "recommended_drug", "recommended_procedure"])
    for pr in protocols:
        w.writerow([pr["diagnosis"], pr["recommended_drug"], pr["recommended_procedure"]])
    buf.write("\nTable 2: one row per patient and diagnosis (patients without a diagnosis have one row with it empty)\n")
    w.writerow(["patient_id", "age", "sex", "doctor", "doctor_specialty", "diagnosis", "medications", "procedures"] + TABLE_STATE)
    for p in patients:
        base = [p["id"], p["age"], p["sex"], (p["doctor"] or {}).get("name", ""), (p["doctor"] or {}).get("specialty", "")]
        tail = ["; ".join(p["medications"]), "; ".join(p["procedures"])] + [_fmt_val(p["state"][k]) if k in p["state"] else "" for k in TABLE_STATE]
        for dx in p["diagnoses"] or [""]:
            w.writerow(base + [dx] + tail)
    return buf.getvalue().rstrip("\n")


def to_flat(patients: list[dict], protocols: list[dict], seed: int) -> str:
    lines = [f"protocol: diagnosis={pr['diagnosis']} | recommended_drug={pr['recommended_drug']} | "
             f"recommended_procedure={pr['recommended_procedure']}" for pr in protocols]
    for p in patients:
        pid = p["id"]
        lines += [f"[{pid}] age={p['age']}", f"[{pid}] sex={p['sex']}"]
        if p["doctor"]:
            lines += [f"[{pid}] doctor={p['doctor']['name']}", f"doctor: {p['doctor']['name']} | specialty={p['doctor']['specialty']}"]
        lines += [f"[{pid}] diagnosis={x}" for x in p["diagnoses"]]
        lines += [f"[{pid}] medication={x}" for x in p["medications"]]
        lines += [f"[{pid}] procedure={x}" for x in p["procedures"]]
        lines += [f"[{pid}] {k}={_fmt_val(v)}" for k, v in p["state"].items()]
    lines = sorted(set(lines))
    random.Random(seed).shuffle(lines)
    return "\n".join(lines)


SERIALIZERS = {"graph": to_graph, "json": to_json, "fhir": to_fhir, "table": to_table, "flat": to_flat}


# ------------------------------------------------------------------ parsing back (proves equal facts)
def _props(s: str) -> dict:
    out = {}
    for m in re.finditer(r'(\w+):("(?:[^"\\]|\\.)*"|[^,}]+)', s):
        v = m.group(2).strip()
        out[m.group(1)] = json.loads(v) if v.startswith('"') else v
    return out


def parse_graph(text: str) -> set[tuple]:
    out = set()
    for line in text.splitlines():
        nodes = re.findall(r"\((\w+) \{(.*?)\}\)", line)
        rel = re.search(r"-\[:(\w+)\]->", line)
        if not nodes:
            continue
        (la, pa), pa_props = nodes[0], _props(nodes[0][1])
        if la == "Patient":
            pid = pa_props["id"]
            if "age" in pa_props:
                out |= {(pid, "age", pa_props["age"]), (pid, "sex", pa_props["sex"])}
            if rel:
                lb, pb = nodes[1][0], _props(nodes[1][1])
                r = rel.group(1)
                if r == "VISITS":
                    out |= {(pid, "doctor", pb["name"]), ("doctor", pb["name"], pb["specialty"])}
                elif r == "HAS_CLINICAL_STATE":
                    out |= {(pid, k, v) for k, v in pb.items()}
                else:
                    kind = {"HAS_DISEASE": "diagnosis", "TREATED_WITH": "medication", "HAD_PROCEDURE": "procedure"}[r]
                    out.add((pid, kind, pb["name"]))
        elif la == "Disease" and rel:
            out.add(("_proto", pa_props["name"], rel.group(1), _props(nodes[1][1])["name"]))
    return _merge_protocols(out)


def _merge_protocols(out: set[tuple]) -> set[tuple]:
    proto = defaultdict(dict)
    for t in [t for t in out if t[0] == "_proto"]:
        proto[t[1]][t[2]] = t[3]
        out.discard(t)
    for dx, d in proto.items():
        out.add(("protocol", dx, d["RECOMMENDED_DRUG"], d["RECOMMENDED_PROCEDURE"]))
    return out


def _from_patient_dicts(patients: list[dict], protocols: list[dict]) -> set[tuple]:
    return fact_set([{**p, "state": p.get("clinical_state", p.get("state", {}))} for p in patients], protocols)


def parse_json(text: str) -> set[tuple]:
    d = json.loads(text)
    return _from_patient_dicts(d["patients"], d["protocols"])


def parse_fhir(text: str) -> set[tuple]:
    res = [e["resource"] for e in json.loads(text)["entry"]]
    docs = {r["id"]: r for r in res if r["resourceType"] == "Practitioner"}
    protocols = [{"diagnosis": r["topic"][0]["text"], "recommended_drug": r["action"][0]["code"][0]["text"],
                  "recommended_procedure": r["action"][1]["code"][0]["text"]} for r in res if r["resourceType"] == "PlanDefinition"]
    pats = {}
    for r in res:
        if r["resourceType"] == "Patient":
            doc = docs[r["generalPractitioner"][0]["reference"].split("/")[1]] if r.get("generalPractitioner") else None
            pats[r["id"]] = {"id": r["id"], "sex": r["gender"], "age": r["extension"][0]["valueInteger"],
                             "doctor": {"name": doc["name"][0]["text"], "specialty": doc["qualification"][0]["code"]["text"]} if doc else None,
                             "diagnoses": [], "medications": [], "procedures": [], "state": {}}
    by_code = {v[1]: k for k, v in STATE_CODES.items()}
    for r in res:
        t = r["resourceType"]
        if t in ("Condition", "MedicationRequest", "Procedure", "Observation"):
            p = pats[r["subject"]["reference"].split("/")[1]]
            if t == "Condition":
                p["diagnoses"].append(r["code"]["text"])
            elif t == "MedicationRequest":
                p["medications"].append(r["medicationCodeableConcept"]["text"])
            elif t == "Procedure":
                p["procedures"].append(r["code"]["text"])
            else:
                p["state"][by_code[r["code"]["coding"][0]["code"]]] = r.get("valueBoolean", (r.get("valueQuantity") or {}).get("value"))
    return fact_set(list(pats.values()), protocols)


def parse_table(text: str) -> set[tuple]:
    t1, t2 = text.split("\n\nTable 2:")
    rows1 = list(csv.reader(io.StringIO(t1.split("\n", 1)[1])))
    protocols = [dict(zip(rows1[0], r)) for r in rows1[1:]]
    rows2 = list(csv.reader(io.StringIO(t2.split("\n", 1)[1])))
    out = set()
    for r in rows2[1:]:
        d = dict(zip(rows2[0], r))
        pid = d["patient_id"]
        out |= {(pid, "age", d["age"]), (pid, "sex", d["sex"])}
        if d["doctor"]:
            out |= {(pid, "doctor", d["doctor"]), ("doctor", d["doctor"], d["doctor_specialty"])}
        if d["diagnosis"]:
            out.add((pid, "diagnosis", d["diagnosis"]))
        out |= {(pid, "medication", x) for x in d["medications"].split("; ") if x}
        out |= {(pid, "procedure", x) for x in d["procedures"].split("; ") if x}
        out |= {(pid, k, d[k]) for k in TABLE_STATE if d[k] != ""}
    out |= {("protocol", p["diagnosis"], p["recommended_drug"], p["recommended_procedure"]) for p in protocols}
    return out


def parse_flat(text: str) -> set[tuple]:
    out = set()
    for line in text.splitlines():
        if line.startswith("protocol: "):
            parts = dict(x.split("=", 1) for x in line[10:].split(" | "))
            out.add(("protocol", parts["diagnosis"], parts["recommended_drug"], parts["recommended_procedure"]))
        elif line.startswith("doctor: "):
            name, spec = line[8:].split(" | specialty=")
            out.add(("doctor", name, spec))
        else:
            m = re.match(r"\[(\w+)\] (\w+)=(.*)", line)
            out.add((m.group(1), m.group(2), m.group(3)))
    return out


PARSERS = {"graph": parse_graph, "json": parse_json, "fhir": parse_fhir, "table": parse_table, "flat": parse_flat}


# ------------------------------------------------------------------ questions with exact answers
def _sample_k(rng: random.Random, all_ids: list[str], must: list[str], k: int = SAMPLE_SIZE) -> list[str]:
    others = [x for x in all_ids if x not in must]
    chosen = must + rng.sample(others, k - len(must))
    rng.shuffle(chosen)
    return chosen


def build_items(facts: dict, per_type: int = 8, seed: int = 2026, k: int = SAMPLE_SIZE) -> list[dict]:
    """Seven question types, `per_type` instances each, every one with a non-empty exact answer
    (except lookups of patients without medications, which are skipped)."""
    P, protos = facts["patients"], facts["protocols"]
    rec = {pr["diagnosis"]: pr for pr in protos}
    ids = sorted(P, key=lambda x: int(x[1:]))
    rng = random.Random(seed)
    items: list[dict] = []

    tag = "" if k == SAMPLE_SIZE else f"@{k}"

    def _sample(rng, all_ids, must):
        return _sample_k(rng, all_ids, must, k)

    def add(qtype, kind, question, sample, gold):
        items.append({"id": f"{qtype}{tag}-{sum(1 for i in items if i['qtype'] == qtype) + 1}", "qtype": qtype,
                      "n_patients": k, "answer_kind": kind, "question": question, "patients": sample, "gold": sorted(gold)})

    def gaps(p):
        return {dx for dx in p["diagnoses"] if dx in rec and rec[dx]["recommended_drug"] not in p["medications"]}

    tries = 0
    while any(sum(1 for i in items if i["qtype"] == t) < per_type for t in QTYPES) and tries < 20000:
        tries += 1
        t = [q for q in QTYPES if sum(1 for i in items if i["qtype"] == q) < per_type][0]
        x = rng.choice(ids)
        px = P[x]
        if t == "lookup":
            if px["medications"]:
                add(t, "drug", f"Which medications is patient {x} receiving?", _sample(rng, ids, [x]), px["medications"])
        elif t == "protocol_gap":
            if len(px["diagnoses"]) >= 2 and gaps(px):
                add(t, "diagnosis", f"For patient {x}: which of their diagnoses have a protocol-recommended drug that "
                    f"is not among the patient's medications?", _sample(rng, ids, [x]), gaps(px))
        elif t == "cohort_gap":
            dx = rng.choice([pr["diagnosis"] for pr in protos])
            sample = _sample(rng, ids, [x])
            gold = {s for s in sample if dx in P[s]["diagnoses"] and rec[dx]["recommended_drug"] not in P[s]["medications"]}
            if gold:
                add(t, "patient", f"Which patients have {dx} but are not receiving the protocol-recommended drug for it?", sample, gold)
        elif t == "cohort_state":
            if not px["diagnoses"] or not px["medications"]:
                continue
            dx, drug = rng.choice(px["diagnoses"]), rng.choice(px["medications"])
            sample = _sample(rng, ids, [x])
            gold = {s for s in sample if dx in P[s]["diagnoses"] and drug in P[s]["medications"]
                    and P[s]["state"].get("map") is not None and P[s]["state"]["map"] < 65}
            if gold:
                add(t, "patient", f"Which patients have {dx}, are receiving {drug}, and have a MAP below 65 mmHg?", sample, gold)
        elif t == "similar":
            sample = _sample(rng, ids, [x])
            gold = {s for s in sample if s != x and len(set(P[s]["diagnoses"]) & set(px["diagnoses"])) >= 2}
            if gold:
                add(t, "patient", f"Which other patients share at least two diagnoses with patient {x}?", sample, gold)
        elif t == "links":
            y = rng.choice(ids)
            if y == x:
                continue
            py = P[y]
            gold = (set(px["diagnoses"]) & set(py["diagnoses"])) | (set(px["medications"]) & set(py["medications"])) \
                | (set(px["procedures"]) & set(py["procedures"]))
            if px["doctor"] and py["doctor"] and px["doctor"]["name"] == py["doctor"]["name"]:
                gold.add(px["doctor"]["name"])
            if len(gold) >= 2:
                add(t, "item", f"List everything patients {x} and {y} have in common: shared diagnoses, medications, "
                    f"procedures and doctor.", _sample(rng, ids, [x, y]), gold)
        elif t == "doctor_view":
            if not px["doctor"]:
                continue
            doc = px["doctor"]["name"]
            sample = _sample(rng, ids, [x])
            gold = {s for s in sample if P[s]["doctor"] and P[s]["doctor"]["name"] == doc and
                    (P[s]["state"].get("vasopressors_active") or (P[s]["state"].get("lactate") or 0) >= 4)}
            if gold:
                add(t, "patient", f"Which patients of {doc} are on vasopressors or have a lactate of at least 4 mmol/L?", sample, gold)
    return items


QTYPES = ["lookup", "protocol_gap", "cohort_gap", "cohort_state", "similar", "links", "doctor_view"]
QTYPE_NAMES = {"lookup": "Lookup (one patient)", "protocol_gap": "Protocol gap (one patient, needs protocol join)",
               "cohort_gap": "Protocol gap across patients", "cohort_state": "Cohort: diagnosis + drug + MAP",
               "similar": "Similar patients (shared diagnoses)", "links": "What two patients share",
               "doctor_view": "Doctor's sickest patients"}


def _item_no(item: dict) -> int:
    return int(item["id"].rsplit("-", 1)[1])


def select_items(facts: dict, per_type: int, k: int = SAMPLE_SIZE) -> list[dict]:
    """The first `per_type` questions of each type for a context of `k` patients. Questions come in
    fixed blocks of 8 per type (block b uses its own seed), so a pilot run, the first run and a larger
    run share their questions and cached answers. Block 0 at 15 patients is the original run."""
    out: list[dict] = []
    for b in range(math.ceil(per_type / BLOCK)):
        seed = 2026 + b if k == SAMPLE_SIZE else 2026 + b + 1000 * k
        for it in build_items(facts, BLOCK, seed, k):
            n = _item_no(it) + b * BLOCK
            if n <= per_type:
                out.append({**it, "id": it["id"].rsplit("-", 1)[0] + f"-{n}"})
    return sorted(out, key=lambda i: (QTYPES.index(i["qtype"]), _item_no(i)))


def select_all(facts: dict, per_type: int, sizes: list[int]) -> list[dict]:
    return [it for k in sizes for it in select_items(facts, per_type, k)]


def context_for(item: dict, facts: dict, fmt: str) -> str:
    pats = [facts["patients"][p] for p in item["patients"]]
    seed = int(hashlib.sha256(item["id"].encode()).hexdigest()[:8], 16)
    return SERIALIZERS[fmt](pats, facts["protocols"], seed)


# ------------------------------------------------------------------ model calls and scoring
def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(s).lower()).strip()


def normalize_answer(raw: list, kind: str, facts: dict) -> set[str]:
    out = set()
    if kind == "patient":
        for x in raw:
            out |= {m.upper() for m in re.findall(r"\b[Pp]\d+\b", str(x))}
        return out
    pools = {"drug": ["drug"], "diagnosis": ["diagnosis"], "item": ["diagnosis", "drug", "procedure", "doctor"]}[kind]
    lookup = {_norm(n): n for pool in pools for n in facts["names"][pool]}
    by_len = sorted(lookup, key=len, reverse=True)
    for x in raw:
        key = _norm(x)
        if key in lookup:
            out.add(lookup[key])
            continue
        # same rule for every format: find known names inside the string ("procedure=CBC draw", "Dr. Wright (doctor)")
        found, rest = [], f" {key} "
        for n in by_len:
            if f" {n} " in rest:
                found.append(lookup[n])
                rest = rest.replace(f" {n} ", " | ")
        if found:
            out.update(found)
        else:
            out.add("?" + str(x))  # an unrecognised item counts against precision
    return out


def score(pred: set[str], gold: set[str]) -> dict[str, float]:
    tp = len(pred & gold)
    p = tp / len(pred) if pred else (1.0 if not gold else 0.0)
    r = tp / len(gold) if gold else 1.0
    f1 = 2 * p * r / (p + r) if p + r else 0.0
    return {"precision": p, "recall": r, "f1": f1, "exact": float(pred == gold)}


def call_model(model: str, question: str, context: str, fmt: str) -> dict:
    from openai import OpenAI
    client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY") or "proxy-injected", max_retries=5, timeout=120)
    user = f"The patient data below is given as {FORMAT_NAMES[fmt]}.\n\n<data>\n{context}\n</data>\n\nQuestion: {question}"
    t0 = time.time()
    r = client.chat.completions.create(model=model, temperature=0, seed=7, max_tokens=500,
                                       response_format={"type": "json_object"},
                                       messages=[{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}])
    text = r.choices[0].message.content or ""
    try:
        ans = json.loads(text).get("answer", [])
        ans = ans if isinstance(ans, list) else [ans]
    except (json.JSONDecodeError, AttributeError):
        ans = []
    return {"raw": text, "answer": ans, "prompt_tokens": r.usage.prompt_tokens,
            "completion_tokens": r.usage.completion_tokens, "seconds": round(time.time() - t0, 2),
            "served_model": r.model}


def _key(model: str, item: dict, fmt: str) -> str:
    return f"{model}|{item['id']}|{fmt}|{hashlib.sha256((item['question'] + ','.join(item['patients'])).encode()).hexdigest()[:10]}"


def load_runs() -> dict[str, dict]:
    runs = {}
    if RUNS.is_file():
        for line in RUNS.read_text().splitlines():
            if line.strip():
                r = json.loads(line)
                runs[r["key"]] = r
    return runs


def run(models: list[str], per_type: int, sizes: list[int] | None = None, workers: int = 8) -> None:
    sizes = sizes or [SAMPLE_SIZE]
    facts = load_facts()
    items = select_all(facts, per_type, sizes)
    for it in items:  # fairness check before spending anything
        ref = fact_set([facts["patients"][p] for p in it["patients"]], facts["protocols"])
        for fmt in FORMATS:
            got = PARSERS[fmt](context_for(it, facts, fmt))
            if got != ref:
                raise AssertionError(f"{fmt} does not carry the same facts for {it['id']}: {sorted(got ^ ref)[:5]}")
    done = {k for k, r in load_runs().items() if not r["raw"].startswith("ERROR")}  # failed calls are retried
    todo = [(m, it, f) for m in models for it in items for f in FORMATS if _key(m, it, f) not in done]
    print(f"{len(items)} items ({'/'.join(map(str, sizes))} patients) x {len(FORMATS)} formats x {len(models)} models; "
          f"{len(todo)} calls to make")
    todo.sort(key=lambda t: len(t[1]["patients"]))  # small contexts first, so partial runs are still usable
    RUNS.parent.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=workers) as pool, open(RUNS, "a", encoding="utf-8") as out:
        futs = {pool.submit(call_model, m, it["question"], context_for(it, facts, f), f): (m, it, f) for m, it, f in todo}
        for n, fut in enumerate(as_completed(futs), 1):
            m, it, f = futs[fut]
            try:
                res = fut.result()
            except Exception as e:  # recorded, scored as an empty answer
                res = {"raw": f"ERROR: {e}", "answer": [], "prompt_tokens": None, "completion_tokens": None,
                       "seconds": None, "served_model": None}
            out.write(json.dumps({"key": _key(m, it, f), "model": m, "item": it["id"], "format": f, **res}) + "\n")
            out.flush()
            if n % 25 == 0:
                print(f"  {n}/{len(todo)}", flush=True)
    summarize(models, per_type, sizes)


# ------------------------------------------------------------------ statistics
def _bootstrap_ci(diffs: list[float], n: int = 4000, seed: int = 1) -> tuple[float, float]:
    if not diffs:
        return (0.0, 0.0)
    rng = random.Random(seed)
    means = sorted(sum(rng.choice(diffs) for _ in diffs) / len(diffs) for _ in range(n))
    return (means[int(0.025 * n)], means[int(0.975 * n) - 1])


def _sign_test(diffs: list[float]) -> float:
    """Two-sided exact sign test on non-zero paired differences."""
    pos, neg = sum(d > 1e-9 for d in diffs), sum(d < -1e-9 for d in diffs)
    n = pos + neg
    if n == 0:
        return 1.0
    k = min(pos, neg)
    p = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return min(1.0, 2 * p)


def _example(items: list[dict], facts: dict) -> dict:
    """One question with the start of its context in every format: shows the same facts, five ways."""
    it = next(i for i in items if i["qtype"] == "protocol_gap")
    one = {**it, "patients": [p for p in it["patients"] if p in it["question"]]}
    return {"question": it["question"], "patient": one["patients"][0],
            "contexts": {f: context_for(one, facts, f)[:1800] for f in FORMATS}}


def _paired(rows: list[dict]) -> dict:
    idx = {(r["model"], r["item"], r["format"]): r["f1"] for r in rows}
    out = {}
    for f in FORMATS[1:]:
        diffs = [idx[(m, i, f)] - idx[(m, i, "graph")] for (m, i, ff) in idx if ff == f and (m, i, "graph") in idx]
        lo, hi = _bootstrap_ci(diffs)
        out[f] = {"mean_f1_minus_graph": round(sum(diffs) / len(diffs), 4) if diffs else None,
                  "ci95": [round(lo, 4), round(hi, 4)], "sign_test_p": round(_sign_test(diffs), 4), "n_pairs": len(diffs),
                  "better": sum(d > 1e-9 for d in diffs), "worse": sum(d < -1e-9 for d in diffs)}
    return out


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 4) if xs else None


def _overall(rows: list[dict], models: list[str]) -> dict:
    by = defaultdict(list)
    for r in rows:
        by[(r["model"], r["format"])].append(r)
        by[("all", r["format"])].append(r)
    return {m: {f: {"f1": _mean([r["f1"] for r in by[(m, f)]]), "exact": _mean([r["exact"] for r in by[(m, f)]]),
                    "prompt_tokens": _mean([r["prompt_tokens"] for r in by[(m, f)]]), "n": len(by[(m, f)]),
                    "errors": sum(r["error"] for r in by[(m, f)])}
                for f in FORMATS} for m in models + ["all"]}


def _per_qtype(rows: list[dict]) -> dict:
    return {q: {f: _mean([r["f1"] for r in rows if r["qtype"] == q and r["format"] == f]) for f in FORMATS} for q in QTYPES}


def summarize(models: list[str] | None = None, per_type: int = 8, sizes: list[int] | None = None) -> dict:
    facts = load_facts()
    runs = load_runs()
    if sizes is None:  # every context size that has answers
        sizes = sorted({SAMPLE_SIZE} | {int(m) for r in runs.values() for m in re.findall(r"@(\d+)-", r["item"])})
    items = select_all(facts, per_type, sizes)
    by_key = defaultdict(list)
    for key, r in runs.items():
        by_key[(r["item"], key.rsplit("|", 1)[1])].append(r)
    rows = []
    for it in items:
        h = _key("", it, "").rsplit("|", 1)[1]
        for r in by_key.get((it["id"], h), []):
            if r["raw"].startswith("ERROR"):  # a failed call (e.g. rate limit) is not an answer
                continue
            pred = normalize_answer(r["answer"], it["answer_kind"], facts)
            rows.append({"model": r["model"], "item": it["id"], "qtype": it["qtype"], "format": r["format"],
                         "n_patients": it["n_patients"],
                         "pred": sorted(pred), "prompt_tokens": r["prompt_tokens"], "error": r["raw"].startswith("ERROR"),
                         **score(pred, set(it["gold"]))})
    models = models or sorted({r["model"] for r in rows})
    rows = [r for r in rows if r["model"] in models]
    # sizes and question types count only once every model answered them in every format
    complete = defaultdict(set)
    for r in rows:
        complete[r["item"]].add((r["model"], r["format"]))
    full = {i for i, s in complete.items() if len(s) == len(models) * len(FORMATS)}
    rows = [r for r in rows if r["item"] in full]
    sizes = [k for k in sizes if any(r["n_patients"] == k for r in rows)]
    items = [it for it in items if it["id"] in full]
    overall, qt, paired = _overall(rows, models), _per_qtype(rows), _paired(rows)
    by_size = {str(k): {"n_items": len({r["item"] for r in rows if r["n_patients"] == k}),
                        "overall": _overall([r for r in rows if r["n_patients"] == k], models),
                        "per_qtype_f1": _per_qtype([r for r in rows if r["n_patients"] == k]),
                        "paired_vs_graph": _paired([r for r in rows if r["n_patients"] == k])} for k in sizes}
    paired_by_qtype = {q: _paired([r for r in rows if r["qtype"] == q]) for q in QTYPES}
    result = {
        "description": "Same facts, five context formats, exact-answer scoring (F1 of answer sets).",
        "models": models, "formats": FORMATS, "format_names": FORMAT_NAMES, "qtypes": QTYPES, "qtype_names": QTYPE_NAMES,
        "n_items": len(items), "per_type": max((_item_no(i) for i in items), default=0),
        "sample_size": SAMPLE_SIZE, "sizes": sizes, "system_prompt": SYSTEM_PROMPT,
        "overall": overall, "per_qtype_f1": qt, "paired_vs_graph": paired,
        "paired_by_qtype": paired_by_qtype, "by_size": by_size,
        "example": _example([i for i in items if i["n_patients"] == SAMPLE_SIZE] or items, facts),
        "items": [{**it, "patients": it["patients"] if it["n_patients"] <= 40 else f"all {it['n_patients']}", "answers": {f"{r['model']}|{r['format']}": {"pred": r["pred"], "f1": round(r["f1"], 3)}
                                     for r in rows if r["item"] == it["id"]}} for it in items],
    }
    RESULTS.write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(f"\nF1 by format (all models, {len(rows)} answers):")
    for f in FORMATS:
        o = overall["all"][f]
        print(f"  {f:6} F1 {o['f1']}  exact {o['exact']}  prompt tokens {o['prompt_tokens']}  errors {o['errors']}")
    print("\nF1 by question type:")
    print("  " + " ".join(f"{f:>7}" for f in FORMATS) + "  type")
    for q in QTYPES:
        print("  " + " ".join(f"{(qt[q][f] or 0):7.3f}" for f in FORMATS) + f"  {q}")
    print("\nPaired difference vs graph (F1), 95% bootstrap CI, sign test:")
    for f, p in paired.items():
        print(f"  {f:6} {p['mean_f1_minus_graph']:+.3f}  CI {p['ci95']}  p={p['sign_test_p']}  better {p['better']} / worse {p['worse']} of {p['n_pairs']}")
    if len(sizes) > 1:
        print("\nF1 by patients in context:")
        print("  " + " ".join(f"{f:>7}" for f in FORMATS) + "  patients (items)")
        for k, b in by_size.items():
            print("  " + " ".join(f"{(b['overall']['all'][f]['f1'] or 0):7.3f}" for f in FORMATS) + f"  {k} ({b['n_items']})")
    return result


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", nargs="+", default=DEFAULT_MODELS)
    ap.add_argument("--items", type=int, default=8, help="instances per question type (per context size)")
    ap.add_argument("--patients", type=int, nargs="+", help=f"patients per context; default {SAMPLE_SIZE}. e.g. --patients 15 40 100")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--summarize", action="store_true", help="only recompute statistics from cached runs")
    args = ap.parse_args()
    if args.summarize:
        summarize(args.models, args.items, args.patients)
    else:
        run(args.models, args.items, args.patients, args.workers)


if __name__ == "__main__":
    main()
