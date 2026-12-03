# Context formats: graph vs nested JSON vs FHIR vs tables

**Question:** when an LLM answers clinical questions, does graph-shaped context help? Or does most of the
benefit come from keeping each patient's facts grouped together, which any structured format can do?

`context_format_benchmark.py` tests this. In the dashboard, open **Context formats**; the API endpoint is
`GET /context-format-benchmark`.

![Context formats results](img/context_formats.png)

## Design

Five formats carry the **same facts** about the **same 15 patients**, in the same order, plus the protocol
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

**Questions:** 7 types × 8 instances = 56. Each instance has its own patient sample and a non-empty exact answer.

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
That makes 560 answers, all saved in `data/context_format_runs.jsonl`.

## Results

| Format | F1 | Exact answer | Prompt tokens | Difference vs graph (95% CI), sign test |
|---|---|---|---|---|
| Graph | **76.8** | 36.6 % | 4,589 | – |
| Nested JSON | 74.7 | 35.7 % | 2,054 | −2.1 pts (−7.0 to +2.4), p = 0.50 |
| Tables | 68.9 | 33.0 % | 1,947 | −7.9 pts (−12.1 to −4.0), p = 0.007 |
| FHIR Bundle | 68.0 | 25.0 % | 11,657 | −8.9 pts (−14.5 to −3.2), p = 0.001 |
| Shuffled lines | 63.2 | 25.0 % | 2,411 | −13.6 pts (−18.9 to −8.6), p < 0.001 |

By model, F1 for graph / JSON / FHIR / tables / shuffled lines:
- **gpt-4o-mini:** 73.6 / 68.0 / 67.7 / 60.6 / 58.0
- **gpt-4.1-mini:** 80.0 / **81.4** / 68.1 / 77.1 / 68.3

By question type, F1 for graph / JSON / FHIR / tables / shuffled lines:

| Type | Graph | JSON | FHIR | Tables | Shuffled lines |
|---|---|---|---|---|---|
| Lookup | 100 | 100 | 100 | 100 | 93.5 |
| Protocol gap (one patient) | 66.0 | 61.6 | 65.2 | 60.8 | 53.3 |
| Protocol gap across patients | 77.3 | **90.0** | 70.0 | 80.8 | 76.2 |
| Cohort with clinical state | 60.8 | 59.7 | 41.1 | 46.4 | 43.8 |
| Similar patients | **83.1** | 77.1 | 69.8 | 64.6 | 62.5 |
| What two patients share | **87.0** | 67.8 | 64.6 | 77.7 | 70.3 |
| Doctor's sickest patients | 63.5 | 66.7 | 64.9 | 52.0 | 42.6 |

## What it means

1. **The reviewer was right: grouping explains most of the old gap.** Nested JSON is statistically
   indistinguishable from the graph overall (−2.1 points, confidence interval includes 0). With
   `gpt-4.1-mini` it is slightly ahead. The shuffled-lines arm, which the old benchmark compared against,
   is the clear loser (−13.6). Much of the graph's earlier advantage came from that arm losing the grouping.
2. **The graph still beats FHIR and flat tables, significantly** (−8.9 and −7.9 points). FHIR spreads one
   patient's facts across many resources linked by references, and is 2.5× longer than the graph and
   5.7× longer than JSON. Tables repeat patient data on every diagnosis row.
3. **Where the graph format may still help is questions that compare patients or follow links:**
   - what two patients share: graph 87.0, JSON 67.8;
   - similar patients: graph 83.1, JSON 77.1.

   JSON was better on the protocol gap across patients (90.0 vs 77.3, p = 0.04). With 16 paired answers
   per type, these per-type differences are suggestive, not conclusive. A larger run is needed to claim them.
4. **For the thesis:** the graph's main value is not the prompt format. It is that the graph is where the
   right facts are found and grouped cheaply (see [GRAPH_VS_FHIR.md](GRAPH_VS_FHIR.md)). As a prompt format,
   the graph is as good as the best grouped alternative, and better than FHIR or tables. It may have an
   edge on relationship-heavy questions.

## Limits

- Two models, one run each at temperature 0. The 112 paired comparisons per format come from 56 questions × 2 models.
- 15 patients per question. Larger contexts may separate the formats more; that is worth testing next.
- The graph format repeats the patient on every line, which is itself a form of grouping. A graph format
  without that repetition would be a further ablation.
- Exact answers come from code over the same facts, so they test reading and joining, not clinical judgment.
- The old benchmark's `graph_grounding_score` still rewards graph vocabulary. Use only exact-answer
  scores when comparing formats.

## Reproduce

```bash
python context_format_benchmark.py                       # 560 calls; resumes from the cache
python context_format_benchmark.py --models gpt-4o-mini --items 3
python context_format_benchmark.py --summarize           # statistics only, from cached answers
```

The script reads `OPENAI_API_KEY`. Cached answers are reused when the question and patient sample are unchanged.
