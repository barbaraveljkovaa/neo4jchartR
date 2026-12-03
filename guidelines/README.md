# Clinical guidelines

This folder will hold the ICU guidelines the app checks care against. It is **empty on purpose**: which
guidelines and versions to use is still to be decided with the supervising professors.

Nothing here is loaded by the app yet. The current rules stay where they are:

- `sepsis_data.py` / `demo_graph_store.py`: the sepsis guideline thresholds
- `seed_data.py`: the outpatient disease protocols (D1–D8)
- `clinical_holds.py`: when a protocol drug or procedure is appropriately withheld

## Proposed layout (to confirm)

One file per guideline and version, for example `surviving-sepsis-campaign-2021.yaml`, each recording:

- **Source:** organisation, title, version, publication date, citation/DOI, and region (international, US, EU, ...).
- **Validity:** the dates the version was in force. Care is judged against the guideline that applied
  at the time (MIMIC-IV care spans roughly 2008–2019, see `anchor_year_group`).
- **Rules:** each with when it applies, the action expected, any time limit, the evidence grade, and
  the section of the guideline it comes from.

Store rules, thresholds and citations only, not copied guideline text (copyright).

## Open questions for the professors

- Which organisations and versions to use (international vs US vs European), topic by topic.
- Whether to judge MIMIC care against the guideline of its time, today's guideline, or both.
- Whether US-only quality measures (e.g. CMS SEP-1) should be included.
- Alert thresholds in the ICU trends and ECG views, chosen as common defaults and to be confirmed:
  HR > 100, SpO₂ < 92 %, temperature < 36 or ≥ 38 °C, lactate 2 and 4 mmol/L, QTc > 470 ms (≥ 500 high risk),
  PR > 200 ms, QRS ≥ 120 ms, and the list of QT-prolonging antibiotics.
