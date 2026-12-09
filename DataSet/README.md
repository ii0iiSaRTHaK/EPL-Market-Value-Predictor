# Rebuilt market value change pipeline

This folder contains the newly gathered raw data. The scripts read `data/` without changing it and write prepared tables, evaluation reports, and model artifacts under `processed/` and `models/`.

## Environment and run

The working interpreter on this machine is Python 3.12. Recreate the local environment if it points to an old Python installation:

```powershell
python3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe train_value_change.py
```

## Modeling definition

Each example starts at a positive Transfermarkt valuation snapshot in the Premier League (`GB1`). Input performance features are Premier League appearance totals from the 365 days strictly before that snapshot. Its label is `log(future_value / snapshot_value)`, where `future_value` is the first later valuation at least 150 days afterward and no more than 300 days afterward. The model therefore estimates a multiplicative change. At inference, apply `current_value * exp(predicted_log_change)`.

DuckDB streams the larger CSV sources and constructs time-bounded joins. Duplicate valuations on a player/date collapse to one row, invalid/nonpositive values and appearances without minutes are excluded, and profile fields are joined by Transfermarkt player ID. Train, validation, and final test windows are chronological; the final test begins 2023-07-01. CatBoost loss variants are selected on validation, then reported once on the untouched test. After the score is frozen, the deployment artifact is refit on all labeled rows. A median-change baseline is reported alongside the models. Reports include log-change errors and euro/value percentage errors.

The FPL season snapshots are also normalized to `processed/fpl_season_players.parquet` and CSV. Their IDs are season-local, so the pipeline does not falsely join them to Transfermarkt IDs. Model inputs are limited to fields the intended FPL/current-value flow can provide: age, broad position, club, current value, and performance totals. Combine current and preceding FPL season totals to approximate the trailing 365-day training window; map starts to appearances and FPL's four position codes to Transfermarkt's broad positions.

`processed/value_change_training.parquet` is the primary reusable training table. `processed/model_comparison.json` records the holdout scores and feature importance. `models/value_change_catboost.joblib` is the full fitted CatBoost model for further research. Training also exports the exact fitted trees into `PL project/models/catboost_standalone.py` and writes a small `PL project/models/value_change_catboost.joblib` inference wrapper. The standalone export preserves CatBoost's tree predictions without requiring its large training package on Vercel.
