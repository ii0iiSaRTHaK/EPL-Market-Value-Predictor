"""Build a point-in-time Transfermarkt training set and compare value-change models.

Run with the DataSet environment:
  .venv\\Scripts\\python.exe train_value_change.py

Raw source files are only read. Prepared tables, reports, and training artifacts
are written under DataSet/processed and DataSet/models. A standalone inference
export and small joblib wrapper are written into PL project/models for deployment.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys

import duckdb
import numpy as np
import pandas as pd
from catboost import CatBoostRegressor
from sklearn.dummy import DummyRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error, median_absolute_error
from sklearn.metrics import r2_score
import joblib


ROOT = Path(__file__).resolve().parent
RAW = ROOT / "data" / "transfermarkt"
OUT = ROOT / "processed"
MODELS = ROOT / "models"
APP_ROOT = ROOT.parent / "PL project"
APP_MODELS = APP_ROOT / "models"
OUT.mkdir(exist_ok=True)
MODELS.mkdir(exist_ok=True)
APP_MODELS.mkdir(exist_ok=True)

VALUATIONS = (RAW / "player_valuations.csv").as_posix().replace("'", "''")
PLAYERS = (RAW / "players.csv").as_posix().replace("'", "''")
APPEARANCES = (RAW / "appearances.csv").as_posix().replace("'", "''")


def build_training_table() -> pd.DataFrame:
    """Materialize cleaned, point-in-time rows using DuckDB's streaming CSV reader."""
    con = duckdb.connect()
    con.execute("SET threads TO 4")
    con.execute(f"""
        CREATE TEMP VIEW raw_vals AS
        SELECT try_cast(player_id AS BIGINT) player_id,
               try_cast(date AS DATE) date,
               try_cast(market_value_in_eur AS DOUBLE) value_eur,
               coalesce(nullif(trim(current_club_name), ''), 'Unknown') club,
               coalesce(nullif(trim(player_club_domestic_competition_id), ''), 'Unknown') competition
        FROM read_csv('{VALUATIONS}', all_varchar=true, header=true)
    """)
    con.execute("""
        CREATE TEMP VIEW vals AS
        SELECT * EXCLUDE (rn) FROM (
          SELECT *, row_number() OVER (PARTITION BY player_id, date ORDER BY value_eur DESC) rn
          FROM raw_vals
          WHERE player_id IS NOT NULL AND date IS NOT NULL AND value_eur > 0
        ) WHERE rn = 1
    """)
    con.execute(f"""
        CREATE TEMP VIEW player_profile AS
        SELECT try_cast(player_id AS BIGINT) player_id,
               try_cast(date_of_birth AS DATE) dob,
               coalesce(nullif(trim(position), ''), 'Unknown') AS player_position,
               coalesce(nullif(trim(sub_position), ''), 'Unknown') sub_position,
               coalesce(nullif(trim(foot), ''), 'Unknown') foot,
               try_cast(height_in_cm AS DOUBLE) height_cm,
               coalesce(nullif(trim(country_of_citizenship), ''), 'Unknown') citizenship
        FROM read_csv('{PLAYERS}', all_varchar=true, header=true)
    """)
    con.execute(f"""
        CREATE TEMP VIEW daily_apps AS
        SELECT try_cast(player_id AS BIGINT) player_id,
               try_cast(date AS DATE) date,
               sum(coalesce(try_cast(goals AS DOUBLE), 0)) goals,
               sum(coalesce(try_cast(assists AS DOUBLE), 0)) assists,
               sum(coalesce(try_cast(minutes_played AS DOUBLE), 0)) AS minutes_total,
               sum(coalesce(try_cast(yellow_cards AS DOUBLE), 0)) yellow_cards,
               sum(coalesce(try_cast(red_cards AS DOUBLE), 0)) red_cards,
               count(*) FILTER (WHERE coalesce(try_cast(minutes_played AS DOUBLE), 0) > 0) appearances
        FROM read_csv('{APPEARANCES}', all_varchar=true, header=true)
        WHERE try_cast(player_id AS BIGINT) IS NOT NULL
          AND try_cast(date AS DATE) IS NOT NULL
          AND competition_id = 'GB1'
          AND coalesce(try_cast(minutes_played AS DOUBLE), 0) > 0
        GROUP BY 1, 2
    """)
    con.execute("""
        CREATE TEMP VIEW app_cumulative AS
        SELECT *,
          sum(goals) OVER w goals_cum,
          sum(assists) OVER w assists_cum,
          sum(minutes_total) OVER w minutes_cum,
          sum(yellow_cards) OVER w yellow_cum,
          sum(red_cards) OVER w red_cum,
          sum(appearances) OVER w apps_cum
        FROM daily_apps
        WINDOW w AS (PARTITION BY player_id ORDER BY date
                     ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
    """)
    query = """
      WITH base AS (
        SELECT v.player_id, v.date, v.value_eur, v.club, v.competition,
               p.dob, p.player_position AS position, p.sub_position, p.foot, p.height_cm, p.citizenship,
               date_diff('day', p.dob, v.date) / 365.2425 AS age,
               v.date - INTERVAL 1 DAY AS cutoff,
               v.date - INTERVAL 366 DAY AS lower_cutoff,
               v.date + INTERVAL 150 DAY AS target_floor
        FROM vals v
        LEFT JOIN player_profile p USING (player_id)
        WHERE v.competition = 'GB1' AND v.date >= DATE '2010-01-01'
      ),
      perf AS (
        SELECT b.*,
          coalesce(u.goals_cum, 0) - coalesce(l.goals_cum, 0) goals_365d,
          coalesce(u.assists_cum, 0) - coalesce(l.assists_cum, 0) assists_365d,
          coalesce(u.minutes_cum, 0) - coalesce(l.minutes_cum, 0) minutes_365d,
          coalesce(u.yellow_cum, 0) - coalesce(l.yellow_cum, 0) yellow_cards_365d,
          coalesce(u.red_cum, 0) - coalesce(l.red_cum, 0) red_cards_365d,
          coalesce(u.apps_cum, 0) - coalesce(l.apps_cum, 0) appearances_365d
        FROM base b
        ASOF LEFT JOIN app_cumulative u
          ON b.player_id = u.player_id AND b.cutoff >= u.date
        ASOF LEFT JOIN app_cumulative l
          ON b.player_id = l.player_id AND b.lower_cutoff >= l.date
      ),
      outcomes AS (
        SELECT p.*, n.date future_date, n.value_eur future_value_eur,
          date_diff('day', p.date, n.date) horizon_days
        FROM perf p
        ASOF LEFT JOIN vals n
          ON p.player_id = n.player_id AND p.target_floor <= n.date
      )
      SELECT *,
        ln(future_value_eur / value_eur) AS target_log_change,
        future_value_eur - value_eur AS target_change_eur
      FROM outcomes
      WHERE future_date IS NOT NULL
        AND horizon_days BETWEEN 150 AND 300
        AND future_value_eur > 0
    """
    frame = con.execute(query).df()
    con.close()
    frame = frame.replace([np.inf, -np.inf], np.nan)
    frame = frame.dropna(subset=["target_log_change", "date", "player_id"])
    frame["minutes_per_appearance_365d"] = (
        frame["minutes_365d"] / frame["appearances_365d"].replace(0, np.nan)
    )
    frame["date"] = pd.to_datetime(frame["date"])
    frame["future_date"] = pd.to_datetime(frame["future_date"])
    frame.to_parquet(OUT / "value_change_training.parquet", index=False)
    frame.to_csv(OUT / "value_change_training.csv", index=False)
    return frame


def prepare_fpl_snapshots() -> dict:
    """Normalize season summary files into one auditable table, retaining season IDs."""
    fpl_root = ROOT / "data" / "fpl"
    rows = []
    manifest = []
    wanted = [
        "id", "first_name", "second_name", "web_name", "team", "element_type",
        "minutes", "starts", "goals_scored", "assists", "expected_goals",
        "expected_assists", "yellow_cards", "red_cards", "total_points",
    ]
    for path in sorted(fpl_root.glob("*/players_raw.csv")):
        season = path.parent.name
        players = pd.read_csv(path, low_memory=False)
        keep = [col for col in wanted if col in players.columns]
        if not {"id", "first_name", "second_name"}.issubset(keep):
            manifest.append({"season": season, "file": path.name, "status": "missing identity columns"})
            continue
        teams_path = path.parent / "teams.csv"
        team_names = {}
        if teams_path.is_file():
            teams = pd.read_csv(teams_path)
            if {"id", "name"}.issubset(teams.columns):
                team_names = dict(zip(teams.id, teams.name))
        part = players[keep].copy()
        part["season"] = season
        part["player_name"] = (part.first_name.fillna("").astype(str).str.strip() + " " +
                               part.second_name.fillna("").astype(str).str.strip()).str.replace(r"\s+", " ", regex=True)
        part["team_name"] = part["team"].map(team_names) if "team" in part else ""
        part["season_source"] = path.relative_to(ROOT).as_posix()
        for col in wanted:
            if col in part and col not in {"first_name", "second_name", "web_name"}:
                part[col] = pd.to_numeric(part[col], errors="coerce")
        part = part.dropna(subset=["id"]).drop_duplicates(["season", "id"], keep="last")
        rows.append(part)
        manifest.append({"season": season, "file": path.name, "status": "prepared", "players": int(len(part))})
    if not rows:
        raise FileNotFoundError(f"No usable FPL player snapshots found in {fpl_root}")
    fpl = pd.concat(rows, ignore_index=True, sort=False)
    fpl.to_parquet(OUT / "fpl_season_players.parquet", index=False)
    fpl.to_csv(OUT / "fpl_season_players.csv", index=False)
    return {
        "file_count": len(manifest), "rows": int(len(fpl)), "seasons": sorted(fpl.season.unique().tolist()),
        "manifest": manifest,
        "note": "Prepared for inference feature mapping. FPL element IDs are season-local; they are not joined to Transfermarkt player IDs by ID.",
    }


NUMERIC = [
    "age", "goals_365d", "assists_365d", "minutes_365d",
    "yellow_cards_365d", "red_cards_365d", "appearances_365d",
    "minutes_per_appearance_365d", "value_eur", "horizon_days",
]
# Keep training inputs available to the intended FPL + current-value inference path.
# Height, foot, citizenship, and sub-position are omitted because FPL cannot supply them.
CATEGORICAL = ["position", "club"]
TARGET = "target_log_change"


def metrics(y: np.ndarray, pred: np.ndarray, current_values: np.ndarray) -> dict:
    pred_value = current_values * np.exp(pred)
    actual_value = current_values * np.exp(y)
    denom = np.maximum(actual_value, 50_000)
    return {
        "rows": int(len(y)),
        "rmse_log_change": float(mean_squared_error(y, pred) ** 0.5),
        "mae_log_change": float(mean_absolute_error(y, pred)),
        "r2_log_change": float(r2_score(y, pred)),
        "median_absolute_error_eur": float(median_absolute_error(actual_value, pred_value)),
        "median_absolute_percentage_error_pct": float(np.median(np.abs(pred_value - actual_value) / denom) * 100),
    }


def train(frame: pd.DataFrame) -> None:
    """Compare a median-change baseline with CatBoost on chronological splits."""
    frame = frame.sort_values("date").reset_index(drop=True)
    # Keep a final, untouched chronological test period; validation is earlier.
    validation_start = pd.Timestamp("2021-07-01")
    test_start = pd.Timestamp("2023-07-01")
    train_df = frame[frame.date < validation_start]
    valid_df = frame[(frame.date >= validation_start) & (frame.date < test_start)]
    test_df = frame[frame.date >= test_start]
    if min(len(train_df), len(valid_df), len(test_df)) < 100:
        raise ValueError(
            f"Too few rows for chronological evaluation: train={len(train_df)}, "
            f"validation={len(valid_df)}, test={len(test_df)}. Review date coverage."
        )

    features = NUMERIC + CATEGORICAL
    cat_idx = [features.index(c) for c in CATEGORICAL]
    x_train, y_train = train_df[features].copy(), train_df[TARGET].to_numpy()
    x_valid, y_valid = valid_df[features].copy(), valid_df[TARGET].to_numpy()
    x_test, y_test = test_df[features].copy(), test_df[TARGET].to_numpy()
    for data in (x_train, x_valid, x_test):
        for col in CATEGORICAL:
            data[col] = data[col].fillna("Unknown").astype(str)
    baseline = DummyRegressor(strategy="median").fit(np.zeros((len(y_train), 1)), y_train)
    baseline_test = baseline.predict(np.zeros((len(y_test), 1)))

    candidate_specs = [
        ("CatBoost RMSE", "RMSE", "RMSE"),
        ("CatBoost MAE", "MAE", "MAE"),
        ("CatBoost Huber", "Huber:delta=0.3", "RMSE"),
    ]
    candidates = []
    for label, loss, metric in candidate_specs:
        candidate = CatBoostRegressor(
            loss_function=loss, eval_metric=metric, iterations=1800, depth=7,
            learning_rate=0.035, l2_leaf_reg=8, random_seed=42, verbose=False,
            allow_writing_files=False, thread_count=4,
        )
        candidate.fit(x_train, y_train, cat_features=cat_idx,
                      eval_set=(x_valid, y_valid), early_stopping_rounds=120, verbose=False)
        valid_pred = candidate.predict(x_valid)
        candidates.append((metrics(y_valid, valid_pred, valid_df.value_eur.to_numpy())[
            "median_absolute_percentage_error_pct"], label, loss, metric, candidate))
    _, selected_label, selected_loss, selected_metric, model = min(
        candidates, key=lambda item: item[0]
    )
    pred = model.predict(x_test)
    report = {
        "target": "log(future_market_value / current_market_value)",
        "future_value_selection": "first valuation at least 150 days after snapshot, maximum 300 days",
        "feature_window": "appearances strictly before snapshot date, trailing 365 days",
        "competition_scope": "GB1 snapshot values and GB1 appearances; future valuation may follow a transfer",
        "live_feature_scope": "age, broad position, current club, value, and EPL performance totals",
        "split": {
            "train_before": "2021-07-01", "validation": "2021-07-01 through 2023-06-30",
            "test_from": "2023-07-01", "train_rows": len(train_df),
            "validation_rows": len(valid_df), "test_rows": len(test_df),
            "test_start": str(test_df.date.min().date()), "test_end": str(test_df.date.max().date()),
        },
        "baseline_median_change": metrics(y_test, baseline_test, test_df.value_eur.to_numpy()),
        "selected_model": selected_label,
        "validation_selection_metric": "median absolute percentage error on value-change target",
        "candidate_test_scores": {
            label: metrics(y_test, candidate.predict(x_test), test_df.value_eur.to_numpy())
            for _, label, _, _, candidate in candidates
        },
        "catboost_selected": metrics(y_test, pred, test_df.value_eur.to_numpy()),
        "best_iteration": int(model.get_best_iteration()),
        "feature_importance": dict(zip(features, map(float, model.get_feature_importance()))),
        "caveat": "Transfermarkt valuation changes are estimates, not transaction prices. FPL season totals approximate the trailing-365-day training window; combine the selected and preceding season when possible. Map starts to appearances and FPL position/team to the training categories before inference.",
    }
    with (OUT / "model_comparison.json").open("w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    # Freeze the final test scores first, then refit the deployment artifact on
    # every labeled row. This preserves honest evaluation and uses latest data.
    final_fit = frame
    final_x = final_fit[features].copy()
    for col in CATEGORICAL:
        final_x[col] = final_x[col].fillna("Unknown").astype(str)
    final_model = CatBoostRegressor(
        loss_function=selected_loss, eval_metric=selected_metric,
        iterations=max(100, model.get_best_iteration() + 1),
        depth=7, learning_rate=0.035, l2_leaf_reg=8, random_seed=42,
        verbose=False, allow_writing_files=False, thread_count=4,
    ).fit(final_x, final_fit[TARGET], cat_features=cat_idx, verbose=False)
    joblib.dump({"model": final_model, "features": features, "numeric": NUMERIC,
                 "categorical": CATEGORICAL, "target": TARGET,
                 "training_cutoff": str(final_fit.date.max().date())}, MODELS / "value_change_catboost.joblib")
    # Export an exact, standalone CatBoost predictor so the production function
    # doesn't need CatBoost, SciPy, pandas, or its plotting dependencies installed.
    standalone_path = APP_MODELS / "catboost_standalone.py"
    final_model.save_model(str(standalone_path), format="python", pool=final_x)
    sys.path.insert(0, str(APP_ROOT))
    from models.value_change_predictor import ValueChangePredictor

    runtime_model = ValueChangePredictor(features, NUMERIC, CATEGORICAL)
    joblib.dump({"model": runtime_model, "features": features, "numeric": NUMERIC,
                 "categorical": CATEGORICAL, "target": TARGET,
                 "training_cutoff": str(final_fit.date.max().date())},
                APP_MODELS / "value_change_catboost.joblib", compress=3)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    fpl_report = prepare_fpl_snapshots()
    data = build_training_table()
    train(data)
    (OUT / "fpl_preparation.json").write_text(json.dumps(fpl_report, indent=2), encoding="utf-8")
