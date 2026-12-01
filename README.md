# 15D SMA Bullish Reversal Scanner

Streamlit scanner for NSE equities using 15-calendar-day candles and Low-based SMAs (6, 11, 23, 46, 93, 186, 372).

## Run locally
```bash
pip install -r requirements.txt
streamlit run app.py
```

## Performance
- Bulk Yahoo Finance downloads in parallel batches instead of one request per symbol.
- Initial history is cached in SQLite.
- Subsequent updates refresh only recent daily history.
- Quick Scan reads the local cache and calculates signals without network calls.
- Nifty 500 constituents are fetched from the Nifty Indices CSV endpoint; falls back to a Nifty 50 starter list if that feed is unavailable.

The initial 16-year history warm-up for 500 names will take longer than a scan. Warm-cache scans should be much faster. On Streamlit Community Cloud, local cache files may be lost after app restarts.

## Signal logic
1. A completed 15D candle closes below at least one Low-based SMA.
2. A later completed 15D candle closes above all seven SMAs.
3. Emit BUY once and reset the setup.

## Data limitations
Yahoo Finance via yfinance is unofficial, may be rate-limited or incomplete, and is not an exchange-licensed feed. Validate candle alignment and results against your chart before using signals.
