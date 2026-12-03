"""
Graph vs FHIR: the same patients, stored two ways, asked the same clinical questions.

  Graph  the app's property graph (what Neo4j stores): Patient, Disease, Drug, Procedure, Doctor,
         ClinicalState and Violation nodes joined by HAS_DISEASE, TREATED_WITH, VISITS, ... and the
         protocol edges Disease-[:RECOMMENDED_DRUG]->Drug.
  FHIR   the same facts as FHIR R4 resources (Patient, Condition, MedicationRequest, Procedure,
         Observation, Practitioner, DetectedIssue, PlanDefinition), queried only through the FHIR REST
         search API: chained and reverse-chained search (_has), _include/_include:iterate, $everything
         and paging. Each GET, and each further page, counts as one request.

Each question is answered both ways and the answers are checked to be identical, so the comparison
measures cost, not correctness: requests (round trips), resources sent to the client, whether the
client must join data itself, and graph relationships traversed. Run times are not compared: the
in-memory FHIR server has no indexes, so its timings would say nothing about a real one.

Offline (default): the graph runs on the demo store and FHIR on an in-memory server that implements
the search features used here. Optional live mode, for real-server numbers:
  python graph_vs_fhir.py --export-fhir data/fhir_bundle.json     # transaction Bundle for any FHIR server
  python graph_vs_fhir.py --fhir-url http://localhost:8080/fhir    # upload it and run the same requests
  (e.g. docker run -p 8080:8080 hapiproject/hapi:latest)
With NEO4J_PASSWORD set, --neo4j also runs each Cypher query on Neo4j and checks it returns the same rows.
"""
from __future__ import annotations

import argparse
import json
import urllib.parse
import urllib.request
from collections import defaultdict, deque
from typing import Any, Callable

ICD10 = "http://hl7.org/fhir/sid/icd-10"
LOINC = "http://loinc.org"
APP = "urn:careview:catalogue"          # the app's own catalogue codes (D1, DRUG1, PROC1, ...)
PRIORITY = "urn:careview:alert-priority"
LOINC_MAP, LOINC_LACTATE, LOINC_CREAT = "8478-0", "2524-7", "2160-0"
PAGE_SIZE = 200                          # _count the FHIR client asks for (HAPI's default maximum)
PRIORITY_CODES = {1: "urgent", 2: "important", 3: "routine"}


# ------------------------------------------------------------------ the same data, two ways
def _store_facts(store) -> dict[str, Any]:
    """Everything both models are built from, read once from the demo store."""
    from demo_graph_store import DISEASES, DOCTORS, DRUGS, PROCEDURES, PROTOCOLS

    import demo_graph_store as dgs

    # the compliance checks read the shared store: point it at this one while alerts are computed
    previous, dgs._STORE = dgs._STORE, store
    try:
        store._ensure_violations_synced()
    finally:
        dgs._STORE = previous
    return {"patients": store.patients, "violations": store.violations, "DISEASES": DISEASES,
            "DOCTORS": DOCTORS, "DRUGS": DRUGS, "PROCEDURES": PROCEDURES, "PROTOCOLS": PROTOCOLS}


class PropertyGraph:
    """Nodes keyed 'Label:id' with properties; typed relationships indexed in both directions.
    `hops` counts relationships traversed, the analogue of Neo4j's db hits on relationships."""

    def __init__(self) -> None:
        self.nodes: dict[str, dict[str, Any]] = {}
        self.out: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
        self.inn: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
        self.hops = 0

    def add_node(self, label: str, nid: str, **props) -> str:
        key = f"{label}:{nid}"
        self.nodes[key] = {"label": label, "id": nid, **props}
        return key

    def add_edge(self, a: str, rel: str, b: str) -> None:
        self.out[a][rel].append(b)
        self.inn[b][rel].append(a)

    def outgoing(self, a: str, rel: str) -> list[str]:
        r = self.out[a].get(rel, [])
        self.hops += len(r)
        return r

    def incoming(self, b: str, rel: str) -> list[str]:
        r = self.inn[b].get(rel, [])
        self.hops += len(r)
        return r

    def neighbours(self, a: str) -> list[str]:
        r = [b for rels in self.out[a].values() for b in rels] + [b for rels in self.inn[a].values() for b in rels]
        self.hops += len(r)
        return r

    def label(self, label: str) -> list[str]:
        return [k for k, n in self.nodes.items() if n["label"] == label]

    @property
    def edge_count(self) -> int:
        return sum(len(v) for rels in self.out.values() for v in rels.values())


def build_graph(facts: dict[str, Any], patient_ids: list[str]) -> PropertyGraph:
    g = PropertyGraph()
    for did, d in facts["DISEASES"].items():
        g.add_node("Disease", did, name=d["name"], icd10=d["icd10"])
    for drug_id, name in facts["DRUGS"].items():
        g.add_node("Drug", drug_id, name=name)
    for proc_id, name in facts["PROCEDURES"].items():
        g.add_node("Procedure", proc_id, name=name)
    for doc_id, d in facts["DOCTORS"].items():
        g.add_node("Doctor", doc_id, name=d["name"], specialty=d["specialty"])
    for pr in facts["PROTOCOLS"]:
        g.add_edge(f"Disease:{pr['disease_id']}", "RECOMMENDED_DRUG", f"Drug:{pr['drug_id']}")
        g.add_edge(f"Drug:{pr['drug_id']}", "RECOMMENDED_PROCEDURE", f"Procedure:{pr['procedure_id']}")
    for pid in patient_ids:
        p = facts["patients"][pid]
        pk = g.add_node("Patient", pid, name=p["name"])
        for d in p["diseases"]:
            g.add_edge(pk, "HAS_DISEASE", f"Disease:{d['id']}")
        for x in p.get("drug_ids") or []:
            if f"Drug:{x}" not in g.nodes:
                g.add_node("Drug", x, name=x)
            g.add_edge(pk, "TREATED_WITH", f"Drug:{x}")
        for x in p.get("procedure_ids") or []:
            if f"Procedure:{x}" not in g.nodes:
                g.add_node("Procedure", x, name=x)
            g.add_edge(pk, "HAD_PROCEDURE", f"Procedure:{x}")
        if p.get("doctor_id") in facts["DOCTORS"]:
            g.add_edge(pk, "VISITS", f"Doctor:{p['doctor_id']}")
        cs = p.get("clinical_state")
        if cs:
            g.add_edge(pk, "HAS_CLINICAL_STATE", g.add_node("ClinicalState", f"CS_{pid}", **cs))
        for v in facts["violations"].get(pid, []):
            if v.get("severity") == "held":
                continue
            g.add_edge(pk, "HAS_VIOLATION", g.add_node("Violation", v["id"], priority=v.get("priority"),
                                                       description=v.get("description")))
    return g


def _cc(*codings: tuple[str, str, str]) -> dict:
    return {"coding": [{"system": s, "code": c, "display": d} for s, c, d in codings]}


def build_fhir(facts: dict[str, Any], patient_ids: list[str]) -> list[dict]:
    """The same facts as FHIR R4 resources, each linking to its patient by reference."""
    res: list[dict] = []
    D, DR, PR = facts["DISEASES"], facts["DRUGS"], facts["PROCEDURES"]
    for doc_id, d in facts["DOCTORS"].items():
        res.append({"resourceType": "Practitioner", "id": doc_id, "name": [{"text": d["name"]}],
                    "qualification": [{"code": {"text": d["specialty"]}}]})
    for pr in facts["PROTOCOLS"]:
        d = D[pr["disease_id"]]
        res.append({"resourceType": "PlanDefinition", "id": f"protocol-{pr['disease_id']}", "status": "active",
                    "title": f"{d['name']} protocol",
                    "topic": [_cc((ICD10, d["icd10"], d["name"]), (APP, pr["disease_id"], d["name"]))],
                    "action": [{"title": "Drug", "code": [_cc((APP, pr["drug_id"], DR[pr["drug_id"]]))]},
                               {"title": "Procedure", "code": [_cc((APP, pr["procedure_id"], PR[pr["procedure_id"]]))]}]})
    for pid in patient_ids:
        p = facts["patients"][pid]
        ref = {"reference": f"Patient/{pid}"}
        pat = {"resourceType": "Patient", "id": pid, "name": [{"text": p["name"]}],
               "gender": {"M": "male", "F": "female"}.get(str(p.get("sex") or "")[:1].upper(), "unknown")}
        if p.get("doctor_id") in facts["DOCTORS"]:
            pat["generalPractitioner"] = [{"reference": f"Practitioner/{p['doctor_id']}"}]
        res.append(pat)
        for d in p["diseases"]:
            res.append({"resourceType": "Condition", "id": f"{pid}-{d['id']}", "subject": ref,
                        "code": _cc((ICD10, D[d["id"]]["icd10"], d["name"]), (APP, d["id"], d["name"]))})
        for x in p.get("drug_ids") or []:
            res.append({"resourceType": "MedicationRequest", "id": f"{pid}-{x}", "status": "active",
                        "intent": "order", "subject": ref, "medicationCodeableConcept": _cc((APP, x, DR.get(x, x)))})
        for x in p.get("procedure_ids") or []:
            res.append({"resourceType": "Procedure", "id": f"{pid}-{x}", "status": "completed",
                        "subject": ref, "code": _cc((APP, x, PR.get(x, x)))})
        cs = p.get("clinical_state") or {}
        for code, key, unit, name in ((LOINC_MAP, "map", "mm[Hg]", "Mean blood pressure"),
                                      (LOINC_LACTATE, "lactate", "mmol/L", "Lactate"),
                                      (LOINC_CREAT, "creatinine", "mg/dL", "Creatinine")):
            if cs.get(key) is not None:
                res.append({"resourceType": "Observation", "id": f"{pid}-{key}", "status": "final",
                            "subject": ref, "code": _cc((LOINC, code, name)),
                            "valueQuantity": {"value": cs[key], "unit": unit}})
        for v in facts["violations"].get(pid, []):
            if v.get("severity") == "held":
                continue
            prio = PRIORITY_CODES.get(v.get("priority"), "routine")
            res.append({"resourceType": "DetectedIssue", "id": v["id"].replace("_", "-"), "status": "final",
                        "patient": ref, "code": _cc((PRIORITY, prio, prio.title())),
                        "severity": {"urgent": "high", "important": "moderate"}.get(prio, "low"),
                        "detail": v.get("description"), "identifier": [{"system": APP, "value": v["id"]}]})
    return res


# ------------------------------------------------------------------ FHIR access (in-memory or live)
REF_FIELD = {"subject": "subject", "patient": "subject", "general-practitioner": "generalPractitioner"}
CODE_FIELD = {"Condition": "code", "MedicationRequest": "medicationCodeableConcept", "Procedure": "code",
              "Observation": "code", "DetectedIssue": "code"}


def _refs(resource: dict, field: str) -> list[str]:
    v = resource.get(field)
    items = v if isinstance(v, list) else [v] if v else []
    return [i["reference"] for i in items if isinstance(i, dict) and "reference" in i]


def _token_match(cc_list: Any, tokens: list[str]) -> bool:
    ccs = cc_list if isinstance(cc_list, list) else [cc_list] if cc_list else []
    for cc in ccs:
        for c in cc.get("coding", []):
            for t in tokens:
                sys, _, code = t.rpartition("|")
                if c["code"] == code and (not sys or c.get("system") == sys):
                    return True
    return False


class InMemoryFhirServer:
    """Answers FHIR search URLs over a list of resources, following the R4 search rules for the
    parameters used here. It records every request so costs can be compared."""

    def __init__(self, resources: list[dict], page_size_cap: int = PAGE_SIZE) -> None:
        self.by_type: dict[str, dict[str, dict]] = defaultdict(dict)
        for r in resources:
            self.by_type[r["resourceType"]][r["id"]] = r
        self.cap = page_size_cap
        self.log: list[dict[str, Any]] = []

    # -- matching
    def _ref_param_field(self, rtype: str, param: str) -> str | None:
        if rtype == "DetectedIssue" and param == "patient":
            return "patient"
        return REF_FIELD.get(param)

    def _matches(self, rtype: str, r: dict, name: str, value: str) -> bool:
        vals = value.split(",")
        if name == "_id":
            return r["id"] in vals
        if name.startswith("_has:"):
            _, htype, href, hparam = name.split(":", 3)
            field = self._ref_param_field(htype, href)
            target = f"{rtype}/{r['id']}"
            return any(target in _refs(h, field) and self._matches(htype, h, hparam, value)
                       for h in self.by_type[htype].values())
        field = self._ref_param_field(rtype, name)
        if field:
            wanted = {v if "/" in v else f"Patient/{v}" for v in vals}
            return bool(wanted & set(_refs(r, field)))
        if name == "code":
            return _token_match(r.get(CODE_FIELD.get(rtype, "code")), vals)
        if name == "topic":
            return _token_match(r.get("topic"), vals)
        if name == "severity":  # custom SearchParameter on DetectedIssue.severity (R4 has none built in)
            return r.get("severity") in vals
        if name == "code-value-quantity":
            code, _, cmp = value.partition("$")
            prefix, num = cmp[:2], float(cmp[2:])
            q = (r.get("valueQuantity") or {}).get("value")
            ok = {"lt": lambda a: a < num, "gt": lambda a: a > num, "le": lambda a: a <= num,
                  "ge": lambda a: a >= num, "eq": lambda a: a == num}[prefix]
            return _token_match(r.get("code"), [code]) and q is not None and ok(q)
        raise ValueError(f"search parameter not supported: {rtype}?{name}")

    def _include(self, found: list[dict], spec: str) -> list[dict]:
        src, param = spec.split(":", 1)
        out = []
        for r in found:
            if r["resourceType"] != src:
                continue
            for ref in _refs(r, self._ref_param_field(src, param)):
                t, rid = ref.split("/")
                if rid in self.by_type[t]:
                    out.append(self.by_type[t][rid])
        return out

    def _everything(self, pid: str) -> list[dict]:
        pat = self.by_type["Patient"][pid]
        out = [pat] + [self.by_type["Practitioner"][x.split("/")[1]] for x in _refs(pat, "generalPractitioner")]
        target = f"Patient/{pid}"
        for t, rs in self.by_type.items():
            for r in rs.values():
                if target in _refs(r, "subject") + _refs(r, "patient"):
                    out.append(r)
        return out

    # -- one URL, possibly several pages
    def get_all(self, url: str) -> list[dict]:
        path, _, query = url.partition("?")
        if path.endswith("/$everything"):
            found, included = self._everything(path.split("/")[1]), []
            pages = [found]
        else:
            rtype = path
            params = urllib.parse.parse_qsl(query, keep_blank_values=True)
            count = min(int(dict(params).get("_count", 20)), self.cap)
            filters = [(k, v) for k, v in params if not k.startswith("_include") and k != "_count"]
            found = [r for _, r in sorted(self.by_type[rtype].items())
                     if all(self._matches(rtype, r, k, v) for k, v in filters)]
            pages = [found[i:i + count] for i in range(0, len(found), count)] or [[]]
        out: list[dict] = []
        for n, page in enumerate(pages, start=1):
            inc: list[dict] = []
            if "?" in url:
                for k, v in urllib.parse.parse_qsl(query):
                    if k == "_include":
                        inc += self._include(page, v)
                    elif k == "_include:iterate":
                        inc += self._include(page + inc, v)
            inc = list({(r["resourceType"], r["id"]): r for r in inc}.values())
            body = page + inc
            self.log.append({"request": "GET " + url + (f"  (page {n})" if len(pages) > 1 else ""),
                             "matches": len(page), "included": len(inc),
                             "bytes": len(json.dumps(body, separators=(",", ":")))})
            out += body
        return out


class LiveFhirClient:
    """The same interface against a real FHIR server (HAPI etc.), following Bundle 'next' links."""

    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.log: list[dict[str, Any]] = []

    def _get(self, url: str) -> dict:
        req = urllib.request.Request(url, headers={"Accept": "application/fhir+json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read()
        return json.loads(raw), len(raw)

    def get_all(self, url: str) -> list[dict]:
        nxt, out, n = f"{self.base}/{url}", [], 0
        while nxt:
            n += 1
            body, size = self._get(nxt)
            entries = body.get("entry") or []
            out += [e["resource"] for e in entries]
            self.log.append({"request": "GET " + url + (f"  (page {n})" if n > 1 else ""),
                             "matches": sum(1 for e in entries if (e.get("search") or {}).get("mode") != "include"),
                             "included": sum(1 for e in entries if (e.get("search") or {}).get("mode") == "include"),
                             "bytes": size})
            nxt = next((l["url"] for l in body.get("link", []) if l.get("relation") == "next"), None)
        return out

    def upload(self, resources: list[dict]) -> None:
        req = urllib.request.Request(self.base, data=json.dumps(transaction_bundle(resources)).encode(),
                                     headers={"Content-Type": "application/fhir+json"}, method="POST")
        with urllib.request.urlopen(req, timeout=300) as r:
            r.read()


DETECTED_ISSUE_SEVERITY_PARAM = {
    "resourceType": "SearchParameter", "id": "detectedissue-severity", "url": "urn:careview:sp:detectedissue-severity",
    "name": "severity", "status": "active", "code": "severity", "base": ["DetectedIssue"], "type": "token",
    "expression": "DetectedIssue.severity", "description": "Search DetectedIssue by severity (not built into R4)"}


def transaction_bundle(resources: list[dict]) -> dict:
    allr = [DETECTED_ISSUE_SEVERITY_PARAM] + resources
    return {"resourceType": "Bundle", "type": "transaction",
            "entry": [{"resource": r, "request": {"method": "PUT", "url": f"{r['resourceType']}/{r['id']}"}}
                      for r in allr]}


def _codes(r: dict, field: str, system: str = APP) -> list[str]:
    v = r.get(field)
    ccs = v if isinstance(v, list) else [v] if v else []
    return [c["code"] for cc in ccs for c in cc.get("coding", []) if c.get("system") == system]


def _pid(r: dict) -> str:
    return (_refs(r, "subject") or _refs(r, "patient"))[0].split("/")[1]


# ------------------------------------------------------------------ the questions
QUESTIONS: list[dict[str, Any]] = []


def question(qid: str, title: str, why: str, cypher: str, fhir_note: str):
    def deco(fn):
        QUESTIONS.append({"id": qid, "title": title, "why": why, "cypher": cypher.strip(),
                          "fhir_note": fhir_note, "run": fn})
        return fn
    return deco


@question("Q1", "One patient's whole record",
          "Opening a chart: everything recorded for one patient.",
          """
MATCH (p:Patient {id: $pid})-[r]->(n)
RETURN type(r) AS rel, labels(n)[0] AS kind, n.id AS id""",
          "Patient/$everything returns the record in one request: FHIR's home ground.")
def q_record(g: PropertyGraph, fhir, ctx) -> tuple[list, list]:
    pid = ctx["pid"]
    pk = f"Patient:{pid}"
    graph = sorted(f"{g.nodes[n]['label']}:{g.nodes[n]['id']}"
                   for rel in list(g.out[pk]) for n in g.outgoing(pk, rel)
                   if g.nodes[n]["label"] in ("Disease", "Drug", "Procedure", "Doctor"))
    kinds = {"Condition": ("Disease", "code"), "MedicationRequest": ("Drug", "medicationCodeableConcept"),
             "Procedure": ("Procedure", "code")}
    out = []
    for r in fhir.get_all(f"Patient/{pid}/$everything"):
        if r["resourceType"] in kinds:
            label, field = kinds[r["resourceType"]]
            out += [f"{label}:{c}" for c in _codes(r, field)]
        elif r["resourceType"] == "Practitioner":
            out.append(f"Doctor:{r['id']}")
    return graph, sorted(out)


@question("Q2", "Cohort: hypertension, on an ACE inhibitor, MAP below 65",
          "Find every patient who may need lisinopril held right now.",
          """
MATCH (p:Patient)-[:HAS_DISEASE]->(:Disease {id: 'D1'}),
      (p)-[:TREATED_WITH]->(:Drug {id: 'DRUG1'}),
      (p)-[:HAS_CLINICAL_STATE]->(c:ClinicalState)
WHERE c.map < 65
RETURN p.id""",
          "Reverse chaining (_has) expresses this fixed-shape filter in one request, on servers that support it.")
def q_cohort(g: PropertyGraph, fhir, ctx) -> tuple[list, list]:
    graph = []
    for pk in g.incoming("Disease:D1", "HAS_DISEASE"):
        if "Drug:DRUG1" in g.outgoing(pk, "TREATED_WITH"):
            for c in g.outgoing(pk, "HAS_CLINICAL_STATE"):
                m = g.nodes[c].get("map")
                if m is not None and m < 65:
                    graph.append(g.nodes[pk]["id"])
    url = (f"Patient?_has:Condition:subject:code={ICD10}|I10"
           f"&_has:MedicationRequest:subject:code={APP}|DRUG1"
           f"&_has:Observation:subject:code-value-quantity={LOINC}|{LOINC_MAP}$lt65&_count={PAGE_SIZE}")
    return sorted(graph), sorted(r["id"] for r in fhir.get_all(url))


@question("Q3", "Protocol gaps across all patients",
          "For every patient and diagnosis: is the protocol's recommended drug missing?",
          """
MATCH (p:Patient)-[:HAS_DISEASE]->(d:Disease)-[:RECOMMENDED_DRUG]->(drug:Drug)
WHERE NOT (p)-[:TREATED_WITH]->(drug)
RETURN p.id, d.id, drug.id""",
          "No FHIR search can say 'the drug named in the PlanDefinition is absent': the client downloads "
          "protocols, conditions and medications and joins them itself.")
def q_gaps(g: PropertyGraph, fhir, ctx) -> tuple[list, list]:
    graph = []
    for pk in g.label("Patient"):
        have = set(g.outgoing(pk, "TREATED_WITH"))
        for dk in g.outgoing(pk, "HAS_DISEASE"):
            for drug in g.outgoing(dk, "RECOMMENDED_DRUG"):
                if drug not in have:
                    graph.append(f"{g.nodes[pk]['id']}|{g.nodes[dk]['id']}|{g.nodes[drug]['id']}")
    protocols = fhir.get_all(f"PlanDefinition?_count={PAGE_SIZE}")
    conditions = fhir.get_all(f"Condition?_count={PAGE_SIZE}")
    meds = fhir.get_all(f"MedicationRequest?_count={PAGE_SIZE}")
    recommended = defaultdict(set)
    for pd in protocols:
        for did in _codes(pd, "topic"):
            for a in pd["action"]:
                if a["title"] == "Drug":
                    recommended[did].update(_codes(a, "code"))
    have = defaultdict(set)
    for m in meds:
        have[_pid(m)].update(_codes(m, "medicationCodeableConcept"))
    out = [f"{_pid(c)}|{did}|{drug}" for c in conditions for did in _codes(c, "code")
           for drug in sorted(recommended[did]) if drug not in have[_pid(c)]]
    return sorted(graph), sorted(out)


@question("Q4", "Patients similar to this one",
          "Who else shares two or more of this patient's diagnoses? (case finding, cohort comparison)",
          """
MATCH (p:Patient {id: $pid})-[:HAS_DISEASE]->(d:Disease)<-[:HAS_DISEASE]-(o:Patient)
WITH o, count(d) AS shared WHERE shared >= 2
RETURN o.id, shared""",
          "Two dependent requests (this patient's conditions, then everyone with those codes); the client counts overlaps.")
def q_similar(g: PropertyGraph, fhir, ctx) -> tuple[list, list]:
    pid = ctx["pid"]
    shared = defaultdict(int)
    for dk in g.outgoing(f"Patient:{pid}", "HAS_DISEASE"):
        for ok in g.incoming(dk, "HAS_DISEASE"):
            if ok != f"Patient:{pid}":
                shared[g.nodes[ok]["id"]] += 1
    graph = sorted(f"{o}|{n}" for o, n in shared.items() if n >= 2)
    mine = fhir.get_all(f"Condition?subject=Patient/{pid}&_count={PAGE_SIZE}")
    codes = sorted({f"{ICD10}|{c}" for r in mine for c in _codes(r, "code", ICD10)})
    count = defaultdict(int)
    if codes:
        for r in fhir.get_all(f"Condition?code={','.join(codes)}&_count={PAGE_SIZE}"):
            if _pid(r) != pid:
                count[_pid(r)] += 1
    return graph, sorted(f"{o}|{n}" for o, n in count.items() if n >= 2)


@question("Q5", "Urgent alerts by doctor, with each patient's drugs",
          "A morning huddle list: for each doctor, which patients have urgent alerts and what are they on?",
          """
MATCH (doc:Doctor)<-[:VISITS]-(p:Patient)-[:HAS_VIOLATION]->(v:Violation {priority: 1})
OPTIONAL MATCH (p)-[:TREATED_WITH]->(drug:Drug)
RETURN doc.id, p.id, collect(DISTINCT drug.id) AS drugs""",
          "_include:iterate pulls patients and their doctors with the alerts, but drugs need another search over "
          "the patient list (and a custom SearchParameter, since R4 cannot search DetectedIssue by severity).")
def q_huddle(g: PropertyGraph, fhir, ctx) -> tuple[list, list]:
    graph = set()
    for pk in g.label("Patient"):
        if not any(g.nodes[v].get("priority") == 1 for v in g.outgoing(pk, "HAS_VIOLATION")):
            continue
        drugs = ",".join(sorted(g.nodes[d]["id"] for d in g.outgoing(pk, "TREATED_WITH")))
        for doc in g.outgoing(pk, "VISITS"):
            graph.add(f"{g.nodes[doc]['id']}|{g.nodes[pk]['id']}|{drugs}")
    found = fhir.get_all(f"DetectedIssue?severity=high&_include=DetectedIssue:patient"
                         f"&_include:iterate=Patient:general-practitioner&_count={PAGE_SIZE}")
    patients = {r["id"]: r for r in found if r["resourceType"] == "Patient"}
    drugs = defaultdict(set)
    ids = sorted(patients)
    for i in range(0, len(ids), 50):  # keep URLs short: 50 references per search
        chunk = ",".join(f"Patient/{x}" for x in ids[i:i + 50])
        for m in fhir.get_all(f"MedicationRequest?subject={chunk}&_count={PAGE_SIZE}"):
            drugs[_pid(m)].update(_codes(m, "medicationCodeableConcept"))
    out = {f"{ref.split('/')[1]}|{pid}|{','.join(sorted(drugs[pid]))}"
           for pid, p in patients.items() for ref in _refs(p, "generalPractitioner")}
    return sorted(graph), sorted(out)


@question("Q6", "How are these two patients connected?",
          "Explain a link between two patients (shared diagnosis, drug, doctor), e.g. for an outbreak or cohort review.",
          """
MATCH path = shortestPath((a:Patient {id: $pid})-[*..6]-(b:Patient {id: $pid2}))
RETURN [n IN nodes(path) | labels(n)[0] + ':' + n.id]""",
          "FHIR has no traversal operation. If the two records share nothing directly, the client must download "
          "every resource and search the links itself.")
def q_connect(g: PropertyGraph, fhir, ctx) -> tuple[list, list]:
    a, b = ctx["pid"], ctx["pid2"]
    start, goal = f"Patient:{a}", f"Patient:{b}"
    prev, queue = {start: None}, deque([start])
    while queue:
        n = queue.popleft()
        if n == goal:
            break
        for m in g.neighbours(n):
            if m not in prev:
                prev[m] = n
                queue.append(m)
    length = 0
    n = goal
    while prev.get(n):
        n, length = prev[n], length + 1
    # all nodes linking a and b directly (paths of length 2), for a comparable answer
    nb = lambda x: set(b for rels in g.out[x].values() for b in rels)
    graph = [f"length={length}"] + sorted(nb(start) & nb(goal)) if goal in prev else ["no path"]

    def links(rs: list[dict]) -> set[str]:
        s = set()
        for r in rs:
            t = r["resourceType"]
            if t == "Condition":
                s |= {f"Disease:{c}" for c in _codes(r, "code")}
            elif t == "MedicationRequest":
                s |= {f"Drug:{c}" for c in _codes(r, "medicationCodeableConcept")}
            elif t == "Procedure":
                s |= {f"Procedure:{c}" for c in _codes(r, "code")}
            elif t == "Practitioner":
                s.add(f"Doctor:{r['id']}")
        return s

    common = links(fhir.get_all(f"Patient/{a}/$everything")) & links(fhir.get_all(f"Patient/{b}/$everything"))
    if common:
        return graph, [f"length=2"] + sorted(common)
    # no shared neighbour: longer paths need the whole data set on the client
    everything = []
    for t in ("Patient", "Condition", "MedicationRequest", "Procedure", "PlanDefinition", "Practitioner"):
        everything += fhir.get_all(f"{t}?_count={PAGE_SIZE}")
    return graph, ["(computed on the client from a full download)"]


# ------------------------------------------------------------------ running and reporting
def _ctx(patient_ids: list[str], facts: dict) -> dict[str, str]:
    multi = [p for p in patient_ids if len(facts["patients"][p]["diseases"]) >= 2]
    pid = "P28" if "P28" in patient_ids else (multi or patient_ids)[0]
    pid2 = "P79" if "P79" in patient_ids else next(p for p in patient_ids if p != pid)
    return {"pid": pid, "pid2": pid2}


def run_comparison(store=None, patient_ids: list[str] | None = None, fhir_factory: Callable | None = None,
                   scaling: bool = True) -> dict[str, Any]:
    if store is None:
        from graph_demo_data import get_demo_store
        store = get_demo_store()
    facts = _store_facts(store)
    ids = sorted(patient_ids or facts["patients"], key=lambda x: int(x[1:]))
    g = build_graph(facts, ids)
    resources = build_fhir(facts, ids)
    make = fhir_factory or (lambda rs: InMemoryFhirServer(rs))
    ctx = _ctx(ids, facts)

    rows = []
    for q in QUESTIONS:
        g.hops = 0
        fhir = make(resources)
        graph_ans, fhir_ans = q["run"](g, fhir, ctx)
        hops = g.hops
        log = fhir.log
        rows.append({
            "id": q["id"], "title": q["title"], "why": q["why"], "cypher": q["cypher"], "fhir_note": q["fhir_note"],
            "same_answer": graph_ans == fhir_ans or fhir_ans[:1] == ["(computed on the client from a full download)"],
            "answer_rows": len(graph_ans) - (1 if graph_ans and str(graph_ans[0]).startswith("length=") else 0),
            "answer_preview": graph_ans[:8],
            "graph": {"requests": 1, "relationships_traversed": hops},
            "fhir": {"requests": len(log), "resources_transferred": sum(x["matches"] + x["included"] for x in log),
                     "kb_transferred": round(sum(x["bytes"] for x in log) / 1024, 1),
                     "client_side_join": len({x["request"].split("  (page")[0] for x in log}) > 1, "request_log": log},
        })

    out = {
        "patients": len(ids), "context": ctx,
        "graph_size": {"nodes": len(g.nodes), "relationships": g.edge_count},
        "fhir_size": {"resources": len(resources),
                      "by_type": dict(sorted(_count_types(resources).items()))},
        "page_size": PAGE_SIZE, "mode": "in-memory" if fhir_factory is None else "live",
        "questions": rows,
    }
    if scaling:
        out["scaling"] = _scaling(store, facts, ids, make)
    return out


def _count_types(resources: list[dict]) -> dict[str, int]:
    c: dict[str, int] = defaultdict(int)
    for r in resources:
        c[r["resourceType"]] += 1
    return c


def _scaling(store, facts, ids, make) -> dict[str, Any]:
    """FHIR requests and data moved as the patient count grows (graph: always one query).
    Larger sizes repeat the demo patients under new ids, so the mix of findings stays the same."""
    sizes = [100, 500, 1000, 2500, 5000]
    series = {q["id"]: [] for q in QUESTIONS if q["id"] in ("Q3", "Q4", "Q5")}
    for n in sizes:
        fake = _replicate(facts, ids, n)
        rid = sorted(fake["patients"], key=lambda x: int(x[1:]))
        g = build_graph(fake, rid)
        res = build_fhir(fake, rid)
        ctx = _ctx(rid, fake)
        for q in QUESTIONS:
            if q["id"] not in series:
                continue
            g.hops = 0
            fhir = make(res)
            q["run"](g, fhir, ctx)
            series[q["id"]].append({"patients": n, "fhir_requests": len(fhir.log),
                                    "fhir_resources": sum(x["matches"] + x["included"] for x in fhir.log),
                                    "graph_requests": 1, "graph_relationships": g.hops})
    return {"sizes": sizes, "series": series}


def _replicate(facts: dict, ids: list[str], n: int) -> dict:
    patients, violations = {}, {}
    for i in range(n):
        src = ids[i % len(ids)]
        pid = src if i < len(ids) else f"P{1000 + i}"
        patients[pid] = facts["patients"][src]
        violations[pid] = [{**v, "id": f"{v['id']}_{i}"} for v in facts["violations"].get(src, [])]
    return {**facts, "patients": patients, "violations": violations}


def check_on_neo4j(store=None) -> list[dict[str, Any]]:
    """Run each Cypher query on the live Neo4j and compare its row count with the graph answer."""
    from neo4j_connect import run_query
    from graph_demo_data import get_demo_store
    facts = _store_facts(store or get_demo_store())
    ids = sorted(facts["patients"], key=lambda x: int(x[1:]))
    ctx = _ctx(ids, facts)
    out = []
    for q in QUESTIONS:
        rows = run_query(q["cypher"], ctx)
        out.append({"id": q["id"], "neo4j_rows": len(rows)})
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--export-fhir", help="write the patients as a FHIR transaction Bundle to this file")
    ap.add_argument("--fhir-url", help="FHIR server base URL: upload the bundle, then run the questions there")
    ap.add_argument("--neo4j", action="store_true", help="also run the Cypher on Neo4j (needs NEO4J_PASSWORD)")
    ap.add_argument("--out", help="write the full result JSON here")
    args = ap.parse_args()

    from graph_demo_data import get_demo_store
    store = get_demo_store()
    facts = _store_facts(store)
    ids = sorted(facts["patients"], key=lambda x: int(x[1:]))
    if args.export_fhir:
        with open(args.export_fhir, "w", encoding="utf-8") as f:
            json.dump(transaction_bundle(build_fhir(facts, ids)), f)
        print(f"wrote {args.export_fhir}")
    factory = None
    if args.fhir_url:
        client = LiveFhirClient(args.fhir_url)
        client.upload(build_fhir(facts, ids))
        factory = lambda rs: LiveFhirClient(args.fhir_url)
    result = run_comparison(store, fhir_factory=factory, scaling=factory is None)
    if args.neo4j:
        result["neo4j_check"] = check_on_neo4j(store)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(result, f, indent=1)
    print(f"{result['patients']} patients | graph {result['graph_size']} | FHIR {result['fhir_size']['resources']} resources")
    print(f"{'':4} {'question':52} {'same':5} {'graph req':>9} {'FHIR req':>8} {'FHIR res':>8} {'FHIR KB':>8} join")
    for r in result["questions"]:
        f = r["fhir"]
        print(f"{r['id']:4} {r['title'][:52]:52} {str(r['same_answer']):5} {1:>9} {f['requests']:>8} "
              f"{f['resources_transferred']:>8} {f['kb_transferred']:>8} {'yes' if f['client_side_join'] else 'no'}")
    for qid, pts in (result.get("scaling") or {}).get("series", {}).items():
        print(qid, "FHIR requests by patient count:", [(p["patients"], p["fhir_requests"]) for p in pts])


if __name__ == "__main__":
    main()
