# EPL-Market-Value-Predictor

**From player performance to a six-month market-value signal.**

**[Open the live web app](https://predict-marketvalue-epl-git-main-larpers13.vercel.app/)**

See [setup and deployment instructions](PL%20project/README.md) and [UI source provenance](PL%20project/UI-IMPLEMENTATION.md).

EPL Market Value Predictor is an end-to-end football analytics project that searches Premier League players, retrieves season statistics, and estimates how a player’s market value could change over the next six months.

The system combines a time-aware training pipeline, CatBoost gradient boosting, a packaged market-value reference, and lightweight serverless inference. Search a player to see their season statistics, the available market-value reference, the predicted percentage change, and the resulting estimate in euros.

## What It Does

- Searches players across historical Premier League season snapshots.
- Retrieves goals, assists, minutes, cards, position, and club information.
- Combines the selected and preceding season to approximate a rolling performance window.
- Looks up the latest available market-value reference and its date.
- Predicts a relative value change over a 180-day horizon.
- Converts the predicted change into an estimated value in euros.
- Serves results through a Python API and a responsive web interface.

The prediction flow is designed to be easy to follow:

```text
Search for a player
        ↓
Fetch season statistics
        ↓
Resolve the available market-value reference
        ↓
Build the model feature row
        ↓
Predict the 180-day value change
        ↓
Display statistics and estimated value in euros
