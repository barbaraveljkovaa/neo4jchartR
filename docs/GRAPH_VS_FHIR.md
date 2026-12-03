# Graph vs FHIR: storing the same patients two ways

`graph_vs_fhir.py` stores the same patients two ways, asks both the same clinical questions, checks that
the answers are identical, and compares what each answer cost. In the dashboard, open it with the
**Graph vs FHIR** button. The API endpoint is `GET /graph-vs-fhir`.

![Graph vs FHIR comparison](img/graph_vs_fhir.png)

## The two models

| | Graph (the app, Neo4j) | FHIR R4 |
|---|---|---|
| Patients | `Patient` nodes | `Patient` |
| Diagnoses | `HAS_DISEASE` → `Disease` | `Condition` (ICD-10 + app code), `subject` → Patient |
| Drugs | `TREATED_WITH` → `Drug` | `MedicationRequest`, `subject` → Patient |
| Procedures | `HAD_PROCEDURE` → `Procedure` | `Procedure` |
| Doctor | `VISITS` → `Doctor` | `Patient.generalPractitioner` → `Practitioner` |
| First-day values | `HAS_CLINICAL_STATE` → `ClinicalState` | `Observation` (LOINC 8478-0 MAP, 2524-7 lactate, 2160-0 creatinine) |
| Alerts | `HAS_VIOLATION` → `Violation` (with triage priority) | `DetectedIssue` (`severity` high/moderate/low) |
| Protocols | `Disease -[:RECOMMENDED_DRUG]-> Drug -[:RECOMMENDED_PROCEDURE]-> Procedure` | `PlanDefinition` (topic = disease, actions = drug, procedure) |

Both models are built from the same demo store, so they hold exactly the same facts.

## Method

- **Graph:** each question is one Cypher query (shown in the dashboard), executed as a traversal of the
  app's property graph. Cost is reported as relationships traversed, the analogue of Neo4j db hits.
- **FHIR:** each question uses only the standard REST search API. Every request is counted, including
  each extra page of results. The client is given the best tools FHIR offers:
  - chained and reverse-chained search (`_has`);
  - `_include` and `_include:iterate`;
  - comma lists, which mean OR;
  - `Patient/$everything`;
  - the largest common page size (`_count=200`, HAPI's default maximum).

  R4 has no built-in search on `DetectedIssue.severity`, so the comparison assumes a custom
  `SearchParameter` for it. The export includes that SearchParameter.
- **Correctness first:** a question only counts when both sides return the same rows. All six do.
- **No speed comparison:** offline, FHIR runs on a small in-memory server with no indexes, so timings
  would say nothing about a real FHIR server. To time real servers, use the live mode below.

## Results (100 MIMIC-IV demo patients)

The data is 440 nodes and 1,153 relationships in the graph, and 1,328 resources in FHIR.

| Question | Graph | FHIR requests | FHIR resources sent | Client-side join | Result |
|---|---|---|---|---|---|
| Q1 One patient's whole record | 1 query | 1 (`$everything`) | 13 | no | tie |
| Q2 Hypertension + ACE inhibitor + MAP < 65 | 1 query | 1 (`_has` ×3) | 8 | no | tie |
| Q3 Protocol gaps across all patients | 1 query | 3 | 356 | yes | graph simpler |
| Q4 Patients similar to this one (≥ 2 shared diagnoses) | 1 query | 2 | 114 | yes | graph simpler |
| Q5 Urgent alerts by doctor, with each patient's drugs | 1 query | 2 | 109 | yes | graph simpler |
| Q6 How are two patients connected? | 1 query (`shortestPath`) | 2 | 32 | yes | graph simpler |

**As the data grows** (larger sizes repeat the demo patients under new ids):

| Patients | Q3 FHIR requests | Q4 | Q5 | Graph |
|---|---|---|---|---|
| 100 | 3 | 2 | 2 | 1 query |
| 1,000 | 19 | 7 | 8 | 1 query |
| 5,000 | 89 | 29 | 36 | 1 query |

## What this shows, and what it does not

- **FHIR is enough for one patient and for fixed-shape filters.** `$everything` and `_has` answer Q1
  and Q2 in one request, the same as the graph. A FHIR client can do these without loss.
- **The graph is simpler for questions across patients that follow relationships.** These are Q3–Q6:
  - protocol gaps, which means comparing patient data against clinical knowledge;
  - similarity between patients;
  - care-team views;
  - paths between records.

  FHIR search cannot express "the drug the protocol recommends is absent" or "how are these two connected".
  The client has to download resources and join them itself. The requests and the data moved grow with
  the number of patients; the graph's single query does not.
- **Not shown here:** speed, storage size, write performance, or how a production FHIR server's database
  (often relational) would run the same joins internally. FHIR is an exchange standard, and many FHIR
  servers store data in SQL. The comparison is between query models: the FHIR REST search API vs a
  graph query language.
- **The design conclusion:** use FHIR at the edges and the graph for reasoning. FHIR is how data enters
  and leaves (EHR exchange, standard codes, regulation). The graph is where multi-patient,
  knowledge-linked questions are asked. `GET /fhir-export` already produces a FHIR transaction Bundle
  from the graph's patients.

## Running it against real servers

```bash
python graph_vs_fhir.py                                   # offline, prints the tables above
python graph_vs_fhir.py --export-fhir data/fhir_bundle.json
docker run -p 8080:8080 hapiproject/hapi:latest           # a real FHIR server
python graph_vs_fhir.py --fhir-url http://localhost:8080/fhir --out results.json
python graph_vs_fhir.py --neo4j                           # also runs each Cypher query on Neo4j (NEO4J_PASSWORD set)
```

`--fhir-url` uploads the Bundle and runs the same request plans over HTTP, following each Bundle's `next`
links. On HAPI, also enable the custom `severity` SearchParameter (it is uploaded with the Bundle; HAPI
may need a reindex) before Q5. **The live mode has not been run against a live server yet.** Check its
results before quoting them.
