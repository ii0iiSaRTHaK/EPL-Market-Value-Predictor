"""Check serverless API contracts with deterministic data; no model packages needed."""

import importlib.util
import math
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch


sys.modules.setdefault("joblib", SimpleNamespace(load=lambda path: None))
source = Path(__file__).resolve().parents[1] / "api" / "index.py"
spec = importlib.util.spec_from_file_location("vercel_api", source)
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)


def row(season, **stats):
    return {"first_name": "Bukayo", "second_name": "Saka", "season": season,
            "element_type": "MID", "minutes": "1000", "goals_scored": "5",
            "assists": "4", "yellow_cards": "2", "red_cards": "0", "starts": "9",
            "birth_date": "2001-09-05", "team_name": "Arsenal", **stats}


class ServerlessApiTests(unittest.TestCase):
    def test_csv_position_codes_and_accent_normalization(self):
        self.assertEqual(api._summary(row("2025-26"))["position"], "Midfielder")
        self.assertEqual(api._normalize("Raya Martín"), "raya martin")
        self.assertTrue(api._matches(row("2025-26"), "sakka"))

    def test_search_keeps_latest_season_and_statistics(self):
        with patch.object(api, "_season_players", side_effect=lambda season: [row(season)]):
            result = api._players("Saka")
        self.assertEqual(len(result["players"]), 1)
        self.assertEqual(result["players"][0]["season"], "2026-27")
        self.assertEqual(result["players"][0]["stats"]["goals"], 5)

    def test_prediction_uses_two_seasons_and_model_position(self):
        captured = []
        def predict(frame):
            captured.append(frame.copy())
            return [math.log(1.2)]
        artifact = {"features": ["age", "goals_365d", "assists_365d", "minutes_365d",
                    "yellow_cards_365d", "red_cards_365d", "appearances_365d",
                    "minutes_per_appearance_365d", "value_eur", "horizon_days", "position", "club"],
                    "categorical": ["position", "club"], "model": SimpleNamespace(predict=predict)}
        with patch.object(api, "_season_players", side_effect=lambda season: [row(season)]), \
             patch.object(api, "_load_model", return_value=artifact), \
             patch.object(api, "_current_market_value", return_value={"value_eur": 10_000_000, "as_of": "2026-06-03", "club": "Arsenal FC"}):
            result = api._predict("2025-26:bukayo saka")
        self.assertEqual(result["predictedValue"], 12_000_000)
        self.assertEqual(result["predictedChangePct"], 20.0)
        self.assertEqual(captured[0].iloc[0]["goals_365d"], 10)
        self.assertEqual(captured[0].iloc[0]["position"], "Midfield")
        self.assertAlmostEqual(captured[0].iloc[0]["age"], 25.3, places=1)

    def test_invalid_selection_does_not_download_data(self):
        with patch.object(api, "_season_players") as fetch:
            with self.assertRaises(ValueError):
                api._predict("1999-00:invalid")
        fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
