"""Read a live-compatible feature row and apply the CatBoost change model."""

import json
import math
import sys
from pathlib import Path

import joblib
import pandas as pd


ROOT = Path(__file__).resolve().parent
MODEL_PATH = ROOT / "models" / "value_change_catboost.joblib"


def predict(row, artifact):
    features = artifact["features"]
    frame = pd.DataFrame([{name: row.get(name) for name in features}], columns=features)
    for name in artifact["categorical"]:
        frame[name] = frame[name].fillna("Unknown").astype(str)
    log_change = float(artifact["model"].predict(frame)[0])
    factor = math.exp(max(min(log_change, 5.0), -5.0))
    current_value = float(row["value_eur"])
    return {
        "predicted_log_change": log_change,
        "predicted_change_pct": round((factor - 1.0) * 100.0, 1),
        "predicted_value_eur": round(current_value * factor),
        "current_value_eur": round(current_value),
    }


def main():
    artifact = joblib.load(MODEL_PATH)
    if "--worker" in sys.argv:
        print(json.dumps({"ready": True}), flush=True)
        for line in sys.stdin:
            try:
                row = json.loads(line)
                print(json.dumps({"ok": True, "result": predict(row, artifact)}), flush=True)
            except Exception as error:
                print(json.dumps({"ok": False, "error": str(error)}), flush=True)
        return
    row = json.load(sys.stdin)
    print(json.dumps(predict(row, artifact)))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"Model inference error: {error}", file=sys.stderr)
        raise SystemExit(1)
