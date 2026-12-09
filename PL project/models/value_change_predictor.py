"""Small adapter around CatBoost's standalone Python model export."""

from .catboost_standalone import apply_catboost_model


class ValueChangePredictor:
    """Expose a CatBoost-compatible ``predict`` method without CatBoost runtime."""

    def __init__(self, features, numeric, categorical):
        self.features = list(features)
        self.numeric = list(numeric)
        self.categorical = list(categorical)

    def predict(self, rows):
        if hasattr(rows, "to_dict"):
            rows = rows.to_dict(orient="records")
        elif isinstance(rows, dict):
            rows = [rows]

        predictions = []
        for row in rows:
            if hasattr(row, "to_dict"):
                row = row.to_dict()
            elif not isinstance(row, dict):
                row = dict(zip(self.features, row))

            float_features = []
            for name in self.numeric:
                value = row.get(name)
                float_features.append(float("nan") if value is None else float(value))
            cat_features = [
                "Unknown" if row.get(name) is None else str(row[name])
                for name in self.categorical
            ]
            predictions.append(apply_catboost_model(float_features, cat_features))
        return predictions
