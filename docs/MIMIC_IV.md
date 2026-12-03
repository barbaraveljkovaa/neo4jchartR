# Real patient data from MIMIC-IV

`mimic_iv_to_records.py` turns MIMIC-IV tables into patients for this app. Its
clinical logic follows MIT-LCP [mimic-code](https://github.com/MIT-LCP/mimic-code).
`import_mimic_sample_patients.py` then loads those patients into Neo4j.

mimic-code itself contains SQL and scripts, not data. The data comes from PhysioNet:

| Dataset | Access | Can be committed? |
|---|---|---|
| [MIMIC-IV Clinical Database Demo v2.2](https://physionet.org/content/mimic-iv-demo/2.2/): 100 patients | Open, ODbL licence | Yes, with attribution. `data/mimic_iv_demo_patients.json` is committed. |
| [MIMIC-IV](https://physionet.org/content/mimiciv/): about 65k ICU stays | Credentialed PhysioNet account, CITI training and a data use agreement | **Never.** The outputs are git-ignored. |

## Quick start (open demo)

```bash
python mimic_iv_to_records.py --download-demo      # raw tables -> data/mimic-iv-demo/ (git-ignored)
python sepsis_data.py full                         # only on an empty graph: base seed + sepsis guideline (CLEARS the database)
python import_mimic_sample_patients.py --file data/mimic_iv_demo_patients.json
```

The JSON is already committed, so if you skip regenerating it you only need the last command.
The import is idempotent: it is keyed on `mimic_subject_id`.

## See them without Neo4j

With no Neo4j configured (no `NEO4J_PASSWORD`), or with `USE_GRAPH_DEMO=1`, the app runs from
built-in data. By default that data is just these 100 MIMIC-IV patients:

```bash
uvicorn api_server:app --port 8000
python dashboard.py
```

`DEMO_PATIENTS=synthetic` brings back the 20 hand-written sample patients, and `DEMO_PATIENTS=all` loads both.
The Graph vs LLM benchmark always runs on the sample patients, because its test cases are written for them.

![MIMIC-IV patient in the dashboard](img/mimic_patient_graph.png)

Sign in as a clinician and type "MIMIC" in the patient search. The 100 patients are P21–P120,
listed under **MIMIC patients**.

## Full MIMIC-IV (on your own machine)

Put the PhysioNet download in a folder that holds `hosp/` and `icu/`, for example `data/mimic-iv/` (git-ignored), then:

```bash
python mimic_iv_to_records.py --full --mimic-dir data/mimic-iv          # -> data/mimic_iv_full_patients.json
python import_mimic_sample_patients.py --file data/mimic_iv_full_patients.json
```

The converter reads CSVs in a single pass, holding only first-day rows in memory. For the full
`chartevents` table (about 30 GB uncompressed), run it with `--limit` first.

## What each patient gets

The converter uses one patient per subject, taken from their **first ICU stay**, and values from the **first 24 hours** of that stay.

| App field | MIMIC-IV source | mimic-code concept |
|---|---|---|
| `Patient` age and sex | `hosp.patients` | – |
| `HAS_DISEASE` D1–D8 | `hosp.diagnoses_icd`, ICD-9/10 prefixes mapped to the seeded catalogue | – |
| `HAS_SYMPTOM` | ICD symptom codes (ICD-10 `R*`, ICD-9 `78*`) | – |
| `TREATED_WITH` drugs | Admission prescriptions matched by name to DRUG1–15 (lisinopril, metformin, albuterol, SSRIs, iron…) | – |
| `HAD_PROCEDURE` | Lab tests in the admission (HbA1c, CBC, iron studies, glucose, urinalysis), plus BP monitoring when BP is charted | – |
| `Encounter` notes | Care unit, length of stay, admission and discharge, top 5 diagnoses | – |
| `Lab` | First-day worst lactate, creatinine, WBC, platelets, bilirubin and Hb, with reference ranges | `firstday/first_day_lab` |
| `sofa_score` and `sofa_*` components | Labs, vitals, GCS, PaO2/FiO2, vasopressor rates, urine output | `score/sofa`, `firstday/first_day_sofa` |
| `map` (minimum), `gcs` (minimum), `creatinine`/`lactate` (maximum) | `icu.chartevents`, `hosp.labevents` | `measurement/vitalsign`, `gcs`, `bg` |
| `vasopressors_active` | Norepinephrine, epinephrine, dopamine, dobutamine, phenylephrine or vasopressin running in the first day | `medication/vasoactive_agent` |
| `antibiotics_active` | Antibiotic prescription active in the first day | `medication/antibiotic` |
| `cultures_ordered` | Microbiology specimen from 24 h before admission to 24 h after | `sepsis/suspicion_of_infection` |
| `suspected_infection`, `sepsis3` | Antibiotic plus culture within the 72 h/24 h windows; Sepsis-3 = that and SOFA ≥ 2 | `sepsis/suspicion_of_infection`, `sepsis3` |
| `sepsis_icd_coded` | A sepsis ICD code (A40/A41/R65.2, 038/995.91/995.92/785.52) | – |
| `qsofa` | Respiratory rate ≥ 22, SBP ≤ 100, GCS < 15 | – |

Patients with suspected infection are linked to DOC6 (Infectious Disease). All others go to DOC9 (Internal Medicine).
In the dashboard's patient list they appear under **MIMIC patients**, with `source = "mimic_iv_demo"` (or `"mimic_iv_full"`).

On the demo, 83 of 100 patients have a first-day SOFA ≥ 2 and 50 meet Sepsis-3. Because many of those
lack antibiotics or vasopressors in the first day, the sepsis-bundle checker finds real violations to explain.

## 72-hour trends

Besides the patient file, the converter writes `data/mimic_iv_demo_trends.json` (or `mimic_iv_full_trends.json`,
git-ignored), keyed by `subject_id`. Times are hours from ICU admission, up to 72 h or the end of the ICU stay.

| Trend | Source | Window |
|---|---|---|
| MAP, heart rate, SpO₂, temperature (°F converted to °C) | `icu.chartevents` 220052/220181/225312, 220045, 220277, 223761/223762; every reading in a plausible range | 0 to 72 h |
| Lactate | `hosp.labevents` 50813 | −6 to 72 h |
| Vasopressors | `icu.inputevents`, one interval per charted rate (the dashboard joins back-to-back rows) | 0 to 72 h |
| Antibiotics | `hosp.prescriptions`, filtered as in `medication/antibiotic.sql` | −6 to 72 h |
| Cultures | `hosp.microbiologyevents`, with whether an organism grew | −6 to 72 h |

On full MIMIC-IV these rows are held in memory for every patient, so run with `--limit` until you know the size.

## 12-lead ECGs (MIMIC-IV-ECG)

MIMIC-IV-ECG v1.0 is open access (ODbL) and uses the same `subject_id` and date shift as MIMIC-IV, so ECG times line
up with the ICU stay. `mimic_ecg.py` picks, for each demo patient, the ECG closest to ICU admission:

```bash
python mimic_ecg.py --download-metadata     # record_list.csv + machine_measurements.csv (~250 MB) into data/mimic-iv-ecg/ (git-ignored)
python mimic_ecg.py                         # downloads the chosen WFDB records, writes data/mimic_iv_demo_ecg.json
```

The output file keeps:
- the standard printout leads at 250 Hz in microvolts (delta-encoded);
- the machine read;
- the intervals from the cart's fiducial points. QTc is computed with Bazett.

92 of the 100 patients have an ECG, and 82 of those are within 72 h of ICU admission.

Cite: Gow B, et al. MIMIC-IV-ECG: Diagnostic Electrocardiogram Matched Subset (version 1.0). PhysioNet (2023).
https://doi.org/10.13026/4nqg-sb35

## Simplifications compared with mimic-code

- SOFA is scored once over the first 24 h. It is not the hourly rolling window, so `sofa_delta_6h` is left empty.
- A patient counts as ventilated if a ventilator mode is charted or the O2 device is an ET tube or tracheostomy. mimic-code uses its full `ventilation` concept.
- PaO2 comes from arterial blood gases. FiO2 comes from the same specimen, or else the last charted FiO2 in the previous 4 h.
- Vasopressor rates are used only when charted in mcg/kg/min. Vasopressin and phenylephrine mark `vasopressors_active` but do not score, as in `sofa.sql`.
- Urine output scores only when about 22 h or more of the stay were observed, as `uo_tm_24hr` does in `sofa.sql`.
- Values are not cleaned beyond mimic-code's plausibility ranges. For example, a MAP of 14 from an arterial-line artefact is kept.

## Citation

Johnson, A., Bulgarelli, L., Pollard, T., Horng, S., Celi, L. A., & Mark, R. (2023). MIMIC-IV Clinical Database Demo (version 2.2). PhysioNet. https://doi.org/10.13026/dp1f-ex47
Johnson, A.E.W., Bulgarelli, L., Shen, L. et al. MIMIC-IV, a freely accessible electronic health record dataset. Sci Data 10, 1 (2023).
Code concepts: MIT-LCP/mimic-code (MIT licence).
