# Research track: multimodal deep learning (v1 study)

This folder holds the original research question behind ICU-MP. It asks whether fusing
time-series vitals and labs (a BiLSTM with attention) with clinical notes (ClinicalBERT), through
a cross-modal fusion layer, predicts ICU mortality better than tabular baselines.

It is kept as a **research and challenger track**. It is not part of the deployable ICU-MP 2.0
service, which uses a transparent, calibrated logistic model; see the top-level
[README](../README.md) and [docs/MODEL_CARD.md](../docs/MODEL_CARD.md).

A model from here could reach patients only by this route:
1. Package it as a sealed, versioned artifact. The challenger slot currently loads only the
   logistic artifact format (`services/mortality_model.py`), so a deep model first needs an
   adapter behind the same `predict()` interface.
2. Run it in shadow mode through `CHALLENGER_MODEL_PATH`, where it is scored and logged but never shown.
3. Show better discrimination *and* calibration on the same local outcomes.
4. Go through the change control described in [docs/REGULATORY.md](../docs/REGULATORY.md).

## Layout

```
configs/config.yaml        data source (synthea | mimic), windows, features, model settings
notebooks/01–09_*.py        acquisition → cohort → features → EDA → baselines → deep learning → fusion → fairness → interpretability
models/                    BiLSTM encoder, attention, ClinicalBERT text encoder, fusion model, baselines
scripts/                   Synthea generation and loading, SQL and pandas feature pipelines, training, ONNX export
results/                   figures and result tables from the study runs
```

## Running it

Run everything from this folder, because the paths in `configs/config.yaml` and the scripts are
relative to it.

```bash
cd research
conda env create -f environment.yml     # or: pip install -r requirements.txt (PyTorch, transformers, …)
python scripts/generate_synthea.py      # synthetic data, no credentials needed
python scripts/train.py
```

MIMIC-IV needs credentialed PhysioNet access. Put it under `data/raw/mimic-iv` and set
`data.source: mimic`. The SQL used by the 2.0 validation harness is in
[`../scripts/sql/mimic/first_day_cohort.sql`](../scripts/sql/mimic/first_day_cohort.sql).
