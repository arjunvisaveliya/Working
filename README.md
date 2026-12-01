# 15D SMA Bullish Reversal Scanner

Local-first Streamlit app for NSE symbols.

## Run locally
```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
streamlit run app.py
```

## Deploy
Deploy this repository on Streamlit Community Cloud with `app.py` as the entry point.

## Signal rules
- 15-calendar-day OHLC bars aggregated from Yahoo Finance daily history.
- SMA periods: 6, 11, 23, 46, 93, 186, 372.
- SMA source: 15D candle LOW.
- Stage 1: completed 15D candle close below at least one SMA.
- Stage 2: a subsequent completed 15D candle close above all seven SMAs.
- Signal state resets after BUY.

## Important limitations
Yahoo Finance through yfinance is an unofficial, changeable data source, subject to rate limits and provider terms. 15D aggregation anchor must be checked against TradingView because candle boundaries may differ. SMA 372 requires roughly 15 years of history. Free Streamlit hosting may not provide persistent local SQLite storage across restarts. This is a research prototype, not investment advice.
