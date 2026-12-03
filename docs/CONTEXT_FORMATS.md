# Context formats: graph vs nested JSON vs FHIR vs tables

**Question:** when an LLM answers clinical questions, does graph-shaped context help? Or does most of the
benefit come from keeping each patient's facts grouped together, which any structured format can do?

`context_format_benchmark.py` tests this. In the dashboard, open **Context formats**; the API endpoint is
`GET /context-format-benchmark`.

![Context formats results](img/context_formats.png)

## Design

Five formats carry the **same facts** about the **same patients**, in the same order, plus the protocol
table (diagnosis → recommended drug and procedure):

| Format | What the model sees |
|---|---|
| Graph | `(Patient {id:"P28"})-[:HAS_DISEASE]->(Disease {name:"Anemia"})`, one relationship per line |
| Nested JSON | one object per patient: `{"id":"P28","diagnoses":[...],"medications":[...],"clinical_state":{...}}` |
| FHIR Bundle | Patient, Condition, MedicationRequest, Procedure, Observation, Practitioner, PlanDefinition resources |
| Tables (CSV) | one row per patient and diagnosis (with that patient's treatments and values), plus a protocol table |
| Shuffled lines | `[P28] diagnosis=Anemia`, one fact per line, shuffled across patients (the old flat arm) |

**Fairness rules, each enforced in code or tests:**
- **Identical facts.** Every format is parsed back into a fact set, and all five sets must be equal for
  every question. This is checked before any model call and in `tests/test_context_format_benchmark.py`.
- **No pre-joined answers.** Protocols are kept apart from the patients in every format, so linking a
  patient's diagnosis to its recommended drug is always the model's job. No alerts or verdicts are included.
- **Identical instructions.** Only one sentence naming the format differs. Unlike the old flat arm, no
  format is told not to connect facts.
- **Format-neutral scoring.** Each answer is a set (patients, drugs, diagnoses or shared items), scored by
  F1 against the exact answer computed from the facts. Known names are matched the same way in every
  format; there are no points for graph vocabulary.

**Questions:** 7 types × 16 instances at each of three context sizes: 15, 40 and all 100 patients, 336 questions in all.
Each instance has its own patient sample and a non-empty exact answer.

| Type | Example |
|---|---|
| Lookup | Which medications is patient P36 receiving? |
| Protocol gap (one patient) | For patient P79: which diagnoses have a recommended drug the patient is not on? |
| Protocol gap across patients | Which patients have Asthma but are not receiving the recommended drug for it? |
| Cohort with clinical state | Which patients have Anxiety, are receiving Omeprazole, and have MAP < 65? |
| Similar patients | Which other patients share at least two diagnoses with patient P114? |
| What two patients share | List everything P112 and P27 have in common. |
| Doctor's sickest patients | Which of Dr. Wright's patients are on vasopressors or have lactate ≥ 4? |

**Models:** `gpt-4o-mini` (the model the app uses) and `gpt-4.1-mini`, at temperature 0 with JSON output.
All answers are saved in `data/context_format_runs.jsonl`.

**Completeness:**
- A question counts only when both models answered it in all five formats.
- Calls that failed are never scored as wrong answers. 218 calls first hit OpenAI's tokens-per-minute limit and were retried.
- 16 questions at 100 patients have no gpt-4.1-mini FHIR answer, because the account's API credit ran out. Those 16 questions are left out for every format.
- The analysis therefore covers 320 questions and 3,200 answers.

## Results

| Format | F1 | Exact answer | Prompt tokens (mean) | Difference vs graph (95% CI) |
|---|---|---|---|---|
| Graph | **63.7** | 27.3 % | 13,729 | – |
| Nested JSON | 62.9 | 26.9 % | 5,967 | −0.8 pts (−2.9 to +1.2), not significant |
| Tables | 57.8 | 23.1 % | 5,745 | −5.9 pts (−8.2 to −3.7) |
| FHIR Bundle | 56.8 | 21.6 % | 36,352 | −6.9 pts (−9.2 to −4.6) |
| Shuffled lines | 47.6 | 15.8 % | 7,084 | −16.1 pts (−18.6 to −13.7) |

The differences are paired by question and model (640 pairs per format). The sign test agrees: JSON p = 0.56; every other format p < 0.001.

### By number of patients in the context

F1 for each format, and the difference from the graph with its 95% CI:

| Patients | Questions | Graph | JSON | FHIR | Tables | Shuffled lines | JSON minus graph | FHIR minus graph |
|---|---|---|---|---|---|---|---|---|
| 15 | 112 | **74.9** | 71.9 | 63.7 | 66.2 | 60.4 | −3.0 (−6.6 to +0.5) | −11.2 (−15.6 to −7.0) |
| 40 | 112 | **62.1** | 60.2 | 54.7 | 57.9 | 45.0 | −1.9 (−5.5 to +1.9) | −7.4 (−11.0 to −3.6) |
| 100 | 96 | 52.3 | **55.3** | 51.1 | 47.8 | 35.8 | +3.0 (−0.2 to +6.6) | −1.2 (−5.3 to +2.9) |

At 100 patients the mean prompt length is:
- graph: 27,278 tokens;
- JSON: 11,770;
- FHIR: 72,958;
- tables: 11,346;
- shuffled lines: 14,011.

### By model

F1 for graph / JSON / FHIR / tables / shuffled lines:
- **gpt-4o-mini:** 59.3 / 54.7 / 54.3 / 48.7 / 43.3
- **gpt-4.1-mini:** 68.0 / **71.0** / 59.2 / 66.9 / 51.9

### By question type

F1 for each format, all sizes pooled, and the JSON-minus-graph difference with its 95% CI:

| Type | Graph | JSON | FHIR | Tables | Shuffled lines | JSON minus graph |
|---|---|---|---|---|---|---|
| Lookup | 99.0 | 100 | 93.7 | 96.4 | 87.6 | +1.0 (0.0 to +3.1) |
| Protocol gap (one patient) | 52.9 | **66.0** | 62.3 | 53.6 | 48.2 | **+13.1 (+6.5 to +20.0)** |
| Protocol gap across patients | 67.0 | 63.0 | 51.1 | 67.1 | 58.2 | −4.1 (−9.4 to +1.1) |
| Cohort with clinical state | 41.4 | 39.7 | 36.8 | 36.4 | 23.3 | −1.8 (−7.7 to +4.3) |
| Similar patients | 57.1 | 54.2 | 48.2 | 44.5 | 37.4 | −2.9 (−6.0 to +0.3) |
| What two patients share | **76.4** | 64.2 | 61.0 | 62.1 | 42.5 | **−12.3 (−18.8 to −5.9)** |
| Doctor's sickest patients | 47.5 | 48.9 | 39.3 | 39.0 | 31.0 | +1.4 (−5.0 to +7.6) |

## What it means

1. **Grouping explains the old gap, as the reviewer suggested.** Nested per-patient JSON and the graph are
   equivalent overall: −0.8 points, with a tight confidence interval of −2.9 to +1.2 from 640 pairs.
   The shuffled-lines arm used in the old benchmark is far behind (−16.1).
   Most of the graph's earlier advantage came from that arm losing the grouping, not from the graph syntax itself.
2. **The graph beats FHIR Bundles and flat tables overall**, by 6.9 and 5.9 points. FHIR is also very
   long: about 73,000 tokens for 100 patients, against 12,000 for JSON. FHIR's gap is largest at 15
   patients (−11.2) and is not significant at 100 patients (−1.2). At that size every format is much
   worse, and 16 FHIR questions are missing.
3. **The graph's real edge is relationships between patients.** On "what do two patients share" it
   leads JSON by 12 points, and the confidence interval excludes zero. This repeats the first run's
   finding. On "similar patients" the graph's lead over JSON is small, and the interval only just
   reaches zero. JSON is clearly better on a single patient's protocol gaps (+13 points).
4. **The results depend on the model.** gpt-4o-mini does best with the graph. gpt-4.1-mini does best with JSON.
5. **For the thesis:** as a prompt format, the graph is as good as the best grouped alternative and
   better than FHIR or flat tables. It has a specific advantage on questions about relationships between
   patients. The main case for the graph remains storage and retrieval: finding and grouping the right
   facts cheaply across many patients (see [GRAPH_VS_FHIR.md](GRAPH_VS_FHIR.md)).

## Limits

- Two models, one run each at temperature 0.
- At 100 patients, 16 of 112 questions are missing a gpt-4.1-mini FHIR answer because the API credit
  ran out. They are left out for all formats, which keeps the comparison paired, but that size rests
  on fewer questions.
- The graph format repeats the patient on every line, which is itself a form of grouping. A graph
  format without that repetition would be a further ablation.
- Exact answers come from code over the same facts, so they test reading and joining, not clinical judgment.
- The old benchmark's `graph_grounding_score` still rewards graph vocabulary. Use only exact-answer
  scores when comparing formats.

## Reproduce

```bash
python context_format_benchmark.py --items 16 --patients 15 40 100   # resumes from the cache; failed calls are retried
python context_format_benchmark.py --models gpt-4o-mini --items 3        # small pilot
python context_format_benchmark.py --summarize --items 16 --patients 15 40 100   # statistics only, no API calls
```

The script reads `OPENAI_API_KEY`. Cached answers are reused when the question and patient sample are unchanged.
