"""Vercel Python entrypoint for the existing player search and model API."""

import csv
from datetime import date, datetime
import io
import json
import math
import re
import unicodedata
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, unquote, urlparse
from urllib.request import urlopen

import joblib
import pandas as pd


ROOT = Path(__file__).resolve().parent.parent
MODEL_PATH = ROOT / "models" / "value_change_catboost.joblib"
MARKET_VALUES_PATH = ROOT / "data" / "current_market_values.json"
DATA_BASE = "https://raw.githubusercontent.com/vaastav/Fantasy-Premier-League/master/data"
SEASONS = ["2022-23", "2023-24", "2024-25", "2025-26", "2026-27"]
_season_cache = {}
_model = None
_market_values = None


def _json(handler, payload, status=200):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _normalize(name):
    value = unicodedata.normalize("NFD", name)
    value = "".join(char for char in value if unicodedata.category(char) != "Mn")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", value.lower())).strip()


def _current_market_value(name, club):
    global _market_values
    if _market_values is None:
        with MARKET_VALUES_PATH.open("r", encoding="utf-8") as source:
            _market_values = json.load(source)
    records = _market_values.get(_normalize(name), [])
    if not records:
        return None
    club_key = re.sub(r"\b(fc|afc|football club)\b", "", _normalize(club)).strip()
    for record in records:
        record_club = re.sub(r"\b(fc|afc|football club)\b", "", _normalize(record.get("club"))).strip()
        if club_key and record_club and (club_key == record_club or club_key in record_club or record_club in club_key):
            return record
    return records[0]


def _season_players(season):
    cached = _season_cache.get(season)
    if cached and cached[0] > time.monotonic():
        return cached[1]
    url = f"{DATA_BASE}/{season}/players_raw.csv"
    try:
        with urlopen(url, timeout=20) as response:
            text = response.read().decode("utf-8-sig")
    except (HTTPError, URLError, TimeoutError) as error:
        raise RuntimeError(f"Historical player data for {season} is unavailable: {error}") from error
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows or "first_name" not in rows[0] or "second_name" not in rows[0]:
        raise RuntimeError(f"Historical player data for {season} has an unexpected format.")
    for row in rows:
        row["season"] = season
    try:
        with urlopen(f"{DATA_BASE}/{season}/teams.csv", timeout=20) as response:
            teams = list(csv.DictReader(io.StringIO(response.read().decode("utf-8-sig"))))
        names = {str(team.get("id", "")): team.get("name", "Unknown") for team in teams}
        for row in rows:
            row["team_name"] = names.get(str(row.get("team", "")), "Unknown")
    except (HTTPError, URLError, TimeoutError):
        for row in rows:
            row["team_name"] = "Unknown"
    _season_cache[season] = (time.monotonic() + 6 * 60 * 60, rows)
    return rows


def _summary(player):
    name = f"{player.get('first_name', '')} {player.get('second_name', '')}".strip()
    positions = {"GK": "Goalkeeper", "DEF": "Defender", "MID": "Midfielder", "FWD": "Attacker", "1": "Goalkeeper", "2": "Defender", "3": "Midfielder", "4": "Attacker"}
    return {
        "id": f"{player['season']}:{_normalize(name)}", "name": name,
        "age": None, "country": "", "height": "", "image": "", "club": "",
        "position": positions.get(str(player.get("element_type", "")), "Player"),
        "subPosition": "", "foot": "", "league": "Premier League", "season": player["season"],
    }


def _distance(left, right):
    previous = list(range(len(right) + 1))
    for i, a in enumerate(left, 1):
        current = [i]
        for j, b in enumerate(right, 1):
            current.append(min(current[-1] + 1, previous[j] + 1, previous[j - 1] + (a != b)))
        previous = current
    return previous[-1]


def _matches(player, query):
    search = _normalize(query)
    name = _normalize(f"{player.get('first_name', '')} {player.get('second_name', '')}")
    if search in name:
        return True
    parts = name.split()
    terms = search.split()
    return bool(terms) and all(
        any(part.startswith(term) or (len(term) >= 5 and _distance(part, term) <= 1) for part in parts)
        for term in terms
    )


def _players(query):
    with ThreadPoolExecutor(max_workers=len(SEASONS)) as pool:
        season_rows = pool.map(_season_players, SEASONS)
        candidates = [player for rows in season_rows for player in rows if _matches(player, query)]
    latest = {}
    for player in candidates:
        key = _normalize(f"{player.get('first_name', '')} {player.get('second_name', '')}")
        if key not in latest or SEASONS.index(player["season"]) > SEASONS.index(latest[key]["season"]):
            latest[key] = player
    ordered = sorted(latest.values(), key=lambda row: float(row.get("minutes") or 0), reverse=True)
    result = []
    for player in ordered[:10]:
        item = _summary(player)
        item["stats"] = {
            "minutes": float(player.get("minutes") or 0),
            "goals": float(player.get("goals_scored") or 0),
            "assists": float(player.get("assists") or 0),
        }
        result.append(item)
    return {"players": result, "providerResults": len(candidates), "seasons": SEASONS}


def _load_model():
    global _model
    if _model is None:
        artifact = joblib.load(MODEL_PATH)
        _model = artifact
    return _model


def _predict(player_id):
    if not MODEL_PATH.is_file():
        raise RuntimeError("The trained CatBoost value-change model file is missing.")
    season, separator, wanted_name = player_id.partition(":")
    if not separator or season not in SEASONS or not wanted_name:
        raise ValueError("Invalid historical player selection. Search again.")
    index = SEASONS.index(season)
    current_rows = _season_players(season)
    prior_rows = _season_players(SEASONS[index - 1]) if index > 0 else []

    def find(rows):
        return next((row for row in rows if _normalize(f"{row.get('first_name', '')} {row.get('second_name', '')}") == wanted_name), None)

    current, prior = find(current_rows), find(prior_rows)
    if not current and not prior:
        raise ValueError("No historical stats were returned for this player.")
    selected = current or prior
    profile = _summary({**selected, "season": season if current else SEASONS[index - 1]})
    value_record = _current_market_value(profile["name"], selected.get("team_name", ""))
    if not value_record:
        raise ValueError("No recent market value is available for this player.")

    def total(key):
        return float((current or {}).get(key) or 0) + float((prior or {}).get(key) or 0)

    birth = selected.get("birth_date")
    try:
        age = (date.today() - datetime.strptime(birth, "%Y-%m-%d").date()).days / 365.2425 if birth else None
    except ValueError:
        age = None
    positions = {"Goalkeeper": "Goalkeeper", "Defender": "Defender", "Midfielder": "Midfield", "Attacker": "Attack"}
    appearances = total("starts")
    features = {
        "age": age, "goals_365d": total("goals_scored"),
        "assists_365d": total("assists"), "minutes_365d": total("minutes"),
        "yellow_cards_365d": total("yellow_cards"), "red_cards_365d": total("red_cards"),
        "appearances_365d": appearances,
        "minutes_per_appearance_365d": total("minutes") / appearances if appearances else None,
        "value_eur": float(value_record["value_eur"]), "horizon_days": 180,
        "position": positions.get(profile["position"], profile["position"]),
        "club": selected.get("team_name") or "Unknown",
    }
    artifact = _load_model()
    frame = pd.DataFrame([{name: features.get(name) for name in artifact["features"]}], columns=artifact["features"])
    for column in artifact["categorical"]:
        frame[column] = frame[column].fillna("Unknown").astype(str)
    log_change = float(artifact["model"].predict(frame)[0])
    factor = math.exp(max(min(log_change, 5.0), -5.0))
    return {
        **profile, "age": None if age is None else round(age, 1), "club": features["club"],
        "currentMarketValue": round(float(value_record["value_eur"])), "currentMarketValueDate": value_record["as_of"],
        "predictedValue": round(float(value_record["value_eur"]) * factor),
        "predictedChangePct": round((factor - 1) * 100, 1),
        "model": "CatBoost market-value change model",
        "dataSource": "Fantasy Premier League historical dataset",
        "statsSeasons": f"{SEASONS[index - 1]} and {season}" if prior else season,
        "statsWindowNote": "The selected and preceding full-season totals approximate the trailing 365-day training window. FPL starts approximate appearances.",
        "features": features,
    }


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        route = urlparse(self.path)
        path = unquote(route.path)
        try:
            if path == "/api/status":
                _json(self, {
                    "provider": "FPL historical datasets", "configured": True,
                    "modelAvailable": MODEL_PATH.is_file(), "modelReady": _model is not None,
                    "modelError": "", "seasons": SEASONS,
                })
            elif path == "/api/players":
                query = parse_qs(route.query).get("q", [""])[0].strip()
                if len(query) > 80:
                    _json(self, {"error": "Search text must be 80 characters or fewer."}, 400)
                elif len(query) < 3:
                    _json(self, {"players": []})
                else:
                    _json(self, _players(query))
            else:
                match = re.fullmatch(r"/api/players/([^/]+)/prediction", path)
                if match:
                    _json(self, _predict(match.group(1)))
                elif path.startswith("/api/"):
                    _json(self, {"error": "Not found"}, 404)
                else:
                    _json(self, {"error": "Not found"}, 404)
        except ValueError as error:
            _json(self, {"error": str(error)}, 400)
        except Exception as error:
            _json(self, {"error": str(error)}, 502)

    def log_message(self, _format, *_args):
        return

