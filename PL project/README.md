# Premier League Player Value

**[Live web app](https://epl-market-value-predictor.vercel.app/)**

A Premier League player search and market-value change estimator. Player names, age, team, and season totals are fetched from public Fantasy Premier League `players_raw.csv` and `teams.csv` datasets hosted by [vaastav/Fantasy-Premier-League](https://github.com/vaastav/Fantasy-Premier-League). Searching a player automatically looks up the latest available market-value reference and runs the CatBoost model in `models/value_change_catboost.joblib` to estimate a six-month relative change.

## Setup

The redesigned interface uses the exact ThreeUI Sylva Living Green source. See [UI-IMPLEMENTATION.md](UI-IMPLEMENTATION.md) for its provenance, build commands, and verification notes. The current frontend build is included; run `npm ci` and `npm run build` when changing UI source.

Requires Node.js 18+ and Python 3.12 or 3.13. No provider API key is needed. Create a project-local Python environment and install the model package into it:

```powershell
python3.12 --version
python3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
node server.js
```

The server automatically uses `.venv\Scripts\python.exe` when it exists. If you already have a different environment, set `PYTHON` to that environment's Python executable before starting Node; install requirements with that same executable using `-m pip install -r requirements.txt`.

Python virtual environments contain an absolute path to the Python installation that created them. Recreate `.venv` on the machine where the server runs if that base Python installation is moved or removed.

Then open [http://localhost:3001](http://localhost:3001). The server fetches and caches season player and team CSVs from 2022/23 through the current 2026/27 snapshot directly from the public dataset repository. Set `PYTHON` to select a specific Python executable if needed.

## Deploy to Vercel

Import this Git repository into Vercel with **Root Directory** set to `PL project` and allow Vercel to detect Python. `vercel.json` installs the frontend dependencies, builds the UI with `npm run build`, and serves `public`. `pyproject.toml` declares the CatBoost inference dependencies and the `api.index:handler` entrypoint. No provider API keys are required.

The serverless and local APIs both load `models/value_change_catboost.joblib`. The player flow fetches season stats by name, resolves the latest available Transfermarkt value from `data/current_market_values.json`, then applies the model’s predicted change factor to that baseline.

After deploying, verify `/api/status`, search for a player, and request a valuation. The API downloads public season CSVs on demand and caches them for six hours per warm function instance.

The upstream repository documents the player season files and their fields in its [data dictionary](https://github.com/vaastav/Fantasy-Premier-League/blob/master/DATA_DICTIONARY.md). This is historical season data rather than live match data.

## Prediction flow

`GET /api/players?q=<name>` searches the external season datasets. Selecting a result calls `GET /api/players/<season:name>/prediction`. The API combines selected and preceding FPL season totals, resolves the latest available value by normalized player name and club, maps everything to the model feature schema, and returns stats, baseline, estimated percentage change, and adjusted value. The prediction is `current value × exp(predicted log change)` at a 180-day horizon.

Training and evaluation scripts are in the repository-level `DataSet/` directory. The deployed artifact uses age, goals, assists, minutes, cards, appearances, position, current value, horizon, and club. FPL starts approximate appearances; current plus preceding season totals approximate a rolling year. FPL does not publish market values, so `data/current_market_values.json` contains the latest available Transfermarkt reference values packaged from the gathered data, with their dates shown alongside the result.

The CatBoost Huber model was selected on a chronological validation window and scored on a later untouched test set through December 2025. Its median absolute percentage error on the six-month value-change task was 15.24%, compared with 16.67% for a median-change baseline. This is a different target from the previous model’s absolute-value error and must not be compared as if it were the same metric. These holdout results are descriptive, not a promise of accuracy on current live data. A market-value estimate is not a transfer-fee prediction.

## Data and model files

`models/value_change_catboost.joblib` is the active app model. Earlier XGBoost artifacts and notebooks remain available for reference.
