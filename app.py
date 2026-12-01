from __future__ import annotations

import io
import sqlite3
import time
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import requests
import streamlit as st
import yfinance as yf

APP_DIR = Path(__file__).parent
DB_PATH = APP_DIR / "scanner_cache.sqlite"
PERIODS = [6, 11, 23, 46, 93, 186, 372]
HISTORY_YEARS = 16  # 372 x 15 calendar days needs about 15.3 years
CHUNK_SIZE = 50
NIFTY500_URLS = [
    "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv",
    "https://archives.nseindia.com/content/indices/ind_nifty500list.csv",
]
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/125 Safari/537.36",
    "Accept": "text/csv,*/*",
    "Referer": "https://www.niftyindices.com/",
}
FALLBACK_NIFTY50 = """RELIANCE
HDFCBANK
ICICIBANK
INFY
TCS
ITC
SBIN
BHARTIARTL
LT
AXISBANK
KOTAKBANK
BAJFINANCE
HINDUNILVR
MARUTI
SUNPHARMA
TITAN
ULTRACEMCO
NTPC
POWERGRID
TATAMOTORS
TATASTEEL
ONGC
M&M
WIPRO
ADANIENT
ASIANPAINT
HCLTECH
COALINDIA
JSWSTEEL
BAJAJFINSV
GRASIM
NESTLEIND
TECHM
INDUSINDBK
DRREDDY
CIPLA
EICHERMOT
APOLLOHOSP
DIVISLAB
BPCL
HEROMOTOCO
BRITANNIA
TATACONSUM
UPL
HINDALCO
ADANIPORTS
SBILIFE
HDFCLIFE
LTIM
TRENT
"""

st.set_page_config(page_title="15D SMA Scanner", page_icon="📈", layout="wide")


def db():
    return sqlite3.connect(DB_PATH, timeout=30)


def init_db():
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS daily_cache (
            symbol TEXT NOT NULL, trade_date TEXT NOT NULL,
            open REAL, high REAL, low REAL, close REAL, volume REAL,
            PRIMARY KEY(symbol, trade_date))""")
        con.execute("CREATE INDEX IF NOT EXISTS idx_daily_symbol_date ON daily_cache(symbol, trade_date)")
        con.execute("CREATE TABLE IF NOT EXISTS app_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")


def get_meta(key):
    with db() as con:
        row = con.execute("SELECT value FROM app_meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def set_meta(key, value):
    with db() as con:
        con.execute("INSERT OR REPLACE INTO app_meta(key,value) VALUES(?,?)", (key, str(value)))


def india_today():
    return pd.Timestamp.now(tz="Asia/Kolkata").date()


def normalize_symbols(values):
    out = []
    for value in values:
        s = str(value).strip().upper().replace(".NS", "")
        if s and s not in out and s not in {"NAN", "NONE"}:
            out.append(s)
    return out


@st.cache_data(ttl=86400, show_spinner=False)
def get_nifty500():
    for url in NIFTY500_URLS:
        try:
            response = requests.get(url, headers=HEADERS, timeout=12)
            response.raise_for_status()
            frame = pd.read_csv(io.StringIO(response.content.decode("utf-8-sig")))
            col = next((c for c in frame.columns if c.strip().lower() == "symbol"), None)
            if col:
                symbols = normalize_symbols(frame[col].dropna().tolist())
                if len(symbols) >= 450:
                    return symbols, f"Live constituents from {url}"
        except Exception:
            continue
    return normalize_symbols(FALLBACK_NIFTY50.splitlines()), "Fallback Nifty 50 list (constituent source unavailable)"


def extract_ticker_frame(raw, ticker):
    if raw is None or raw.empty:
        return pd.DataFrame()
    if isinstance(raw.columns, pd.MultiIndex):
        part = None
        for level in range(raw.columns.nlevels):
            vals = raw.columns.get_level_values(level)
            if ticker in vals:
                part = raw.xs(ticker, axis=1, level=level, drop_level=True)
                break
        if part is None:
            return pd.DataFrame()
        raw = part
    needed = ["Open", "High", "Low", "Close", "Volume"]
    if not all(c in raw.columns for c in needed):
        return pd.DataFrame()
    frame = raw[needed].copy()
    idx = pd.to_datetime(frame.index)
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_localize(None)
    frame.index = idx.normalize()
    frame = frame[~frame.index.duplicated(keep="last")].sort_index()
    return frame.dropna(subset=["Open", "High", "Low", "Close"])


def bulk_download(symbols, period_start, period_end=None, progress=None, label="Downloading"):
    """Download many NSE tickers in parallel batches rather than one HTTP request per stock."""
    saved = 0
    chunks = [symbols[i:i + CHUNK_SIZE] for i in range(0, len(symbols), CHUNK_SIZE)]
    for n, chunk in enumerate(chunks, 1):
        tickers = [s + ".NS" for s in chunk]
        try:
            kwargs = dict(
                tickers=tickers, start=period_start, interval="1d",
                group_by="ticker", auto_adjust=False, actions=False,
                threads=True, progress=False, timeout=25,
            )
            if period_end:
                kwargs["end"] = period_end
            raw = yf.download(**kwargs)
            rows = []
            for symbol, ticker in zip(chunk, tickers):
                frame = extract_ticker_frame(raw, ticker)
                if frame.empty:
                    continue
                for dt, row in frame.iterrows():
                    vals = [row.get(c) for c in ["Open", "High", "Low", "Close", "Volume"]]
                    vals = [None if pd.isna(v) else float(v) for v in vals]
                    rows.append((symbol, dt.strftime("%Y-%m-%d"), *vals))
            if rows:
                with db() as con:
                    con.executemany("""INSERT OR REPLACE INTO daily_cache
                        (symbol,trade_date,open,high,low,close,volume)
                        VALUES (?,?,?,?,?,?,?)""", rows)
                saved += len(set(r[0] for r in rows))
        except Exception as exc:
            st.warning(f"{label}: batch {n}/{len(chunks)} had a data-provider error: {exc}")
        if progress:
            progress.progress(n / max(1, len(chunks)), text=f"{label}: batch {n}/{len(chunks)}")
    return saved


def cached_symbols():
    with db() as con:
        return {r[0] for r in con.execute("SELECT DISTINCT symbol FROM daily_cache")}


def load_cache(symbols):
    """One SQLite read for the whole universe; avoid 500 connections/queries."""
    if not symbols:
        return {}
    frames = {}
    with db() as con:
        for start in range(0, len(symbols), 400):
            group = symbols[start:start + 400]
            placeholders = ",".join("?" for _ in group)
            frame = pd.read_sql_query(
                f"""SELECT symbol,trade_date,open,high,low,close,volume
                    FROM daily_cache WHERE symbol IN ({placeholders})
                    ORDER BY symbol,trade_date""", con, params=group)
            if frame.empty:
                continue
            frame["trade_date"] = pd.to_datetime(frame["trade_date"])
            for symbol, part in frame.groupby("symbol", sort=False):
                part = part.set_index("trade_date").drop(columns="symbol")
                part.columns = ["Open", "High", "Low", "Close", "Volume"]
                frames[symbol] = part
    return frames


def make_15d_bars(daily, anchor):
    if daily.empty:
        return pd.DataFrame()
    return daily.resample(
        "15D", origin=pd.Timestamp(anchor), label="right", closed="right"
    ).agg({"Open": "first", "High": "max", "Low": "min",
           "Close": "last", "Volume": "sum"}).dropna(
               subset=["Open", "High", "Low", "Close"])


def evaluate(bars):
    if bars.empty:
        return None
    x = bars.copy()
    # One vectorized rolling pass per required period.
    low = x["Low"]
    sma = pd.concat({p: low.rolling(p, min_periods=p).mean() for p in PERIODS}, axis=1)
    valid = sma.notna().all(axis=1)
    # Compare NumPy arrays explicitly: Series-vs-DataFrame alignment is ambiguous
    # in recent pandas versions and raises a TypeError on Streamlit Cloud.
    close_values = x["Close"].to_numpy(dtype=float).reshape(-1, 1)
    sma_values = sma.to_numpy(dtype=float)
    valid_values = valid.to_numpy(dtype=bool)
    below_any = pd.Series(
        (close_values < sma_values).any(axis=1) & valid_values, index=x.index
    )
    above_all = pd.Series(
        (close_values > sma_values).all(axis=1) & valid_values, index=x.index
    )

    armed = False
    setup_date = None
    signal_date = None
    for i in range(len(x)):
        if not valid.iloc[i]:
            continue
        if armed:
            if above_all.iloc[i]:
                signal_date = x.index[i]
                armed, setup_date = False, None
        elif below_any.iloc[i]:
            armed, setup_date = True, x.index[i]

    valid_dates = x.index[valid]
    if valid_dates.empty:
        return None
    last = valid_dates[-1]
    last_i = x.index.get_loc(last)
    if signal_date == last:
        status = "BUY"
    elif armed:
        status = "WAITING FOR CONFIRMATION"
    else:
        status = "SETUP ARMED" if below_any.iloc[last_i] else "NO ACTIVE SETUP"
    return {
        "status": status, "last_date": last,
        "last_close": float(x.loc[last, "Close"]),
        "setup_date": setup_date, "signal_date": signal_date,
    }


def scan_universe(symbols, cache, anchor, progress):
    results = []
    for i, symbol in enumerate(symbols, 1):
        daily = cache.get(symbol)
        if daily is None or daily.empty:
            results.append({"Symbol": symbol, "Status": "DATA UNAVAILABLE",
                            "Close": None, "15D candle": None, "Setup date": None,
                            "Signal date": None})
        else:
            bars = make_15d_bars(daily, anchor)
            # The last bucket is complete only after its right-hand boundary.
            completed = bars.loc[bars.index < pd.Timestamp.now().normalize()]
            r = evaluate(completed)
            if not r:
                results.append({"Symbol": symbol, "Status": "INSUFFICIENT DATA",
                                "Close": None, "15D candle": None, "Setup date": None,
                                "Signal date": None})
            else:
                results.append({
                    "Symbol": symbol, "Status": r["status"],
                    "Close": round(r["last_close"], 2),
                    "15D candle": r["last_date"].strftime("%Y-%m-%d") if r.get("last_date") else r["last_date"].strftime("%Y-%m-%d"),
                    "Setup date": r["setup_date"].strftime("%Y-%m-%d") if r["setup_date"] is not None else "",
                    "Signal date": r["signal_date"].strftime("%Y-%m-%d") if r["signal_date"] is not None else "",
                })
        if i % 20 == 0 or i == len(symbols):
            progress.progress(i / max(1, len(symbols)), text=f"Calculating signals: {i}/{len(symbols)}")
    return pd.DataFrame(results)


init_db()
st.title("📈 15D SMA Bullish Reversal Scanner")
st.markdown("""<style>.block-container{padding-top:1.6rem;max-width:1440px}[data-testid="stMetric"]{background:#1118270a;border:1px solid #94a3b833;padding:14px 16px;border-radius:14px}div.stButton>button{border-radius:10px;min-height:44px;font-weight:600}[data-testid="stTabs"] button{font-weight:600}</style>""", unsafe_allow_html=True)
st.caption("NSE · Nifty 500 · 15-calendar-day candles · Low-based SMAs")

nifty500, universe_source = get_nifty500()
with st.sidebar:
    st.header("Universe")
    choice = st.radio("Stocks to scan", ["Nifty 500", "Custom symbols", "Upload CSV"])
    if choice == "Nifty 500":
        symbols = nifty500
        st.caption(f"{len(symbols)} symbols · {universe_source}")
    elif choice == "Custom symbols":
        raw = st.text_area("NSE symbols", "RELIANCE, HDFCBANK, INFY, TCS", height=160)
        symbols = normalize_symbols(raw.replace(",", "\n").replace(";", "\n").splitlines())
    else:
        upload = st.file_uploader("CSV with Symbol column", type=["csv"])
        symbols = []
        if upload:
            try:
                frame = pd.read_csv(upload)
                col = next((c for c in frame.columns if c.strip().lower() == "symbol"), frame.columns[0])
                symbols = normalize_symbols(frame[col].dropna().tolist())
            except Exception as exc:
                st.error(f"Could not read CSV: {exc}")
    anchor = st.date_input("15D bucket anchor", value=date(1970, 1, 1))
    st.caption("SMAs: 6 · 11 · 23 · 46 · 93 · 186 · 372")
    st.caption(f"History required: about {HISTORY_YEARS} years")

init = cached_symbols()
cached_count = sum(s in init for s in symbols)
m1, m2, m3 = st.columns(3)
m1.metric("Selected stocks", len(symbols))
m2.metric("Stocks cached", cached_count)
m3.metric("Stocks needing history", max(0, len(symbols) - cached_count))

today_ist = india_today()
last_refresh = get_meta("last_daily_refresh")
auto_refresh_due = last_refresh != today_ist.isoformat() and cached_count > 0
left, middle, right = st.columns([1.25, 1, 1])
with left:
    update = st.button("⚡ Update history + scan", type="primary", use_container_width=True)
with middle:
    quick = st.button("🚀 Quick scan", use_container_width=True)
with right:
    force_refresh = st.button("↻ Refresh today", use_container_width=True)
if auto_refresh_due:
    st.info("Daily data refresh is due. Updating recent prices and recalculating the scanner…")
if (auto_refresh_due or force_refresh) and symbols and cached_count > 0:
    bar = st.progress(0, text="Refreshing latest daily prices…")
    recent_start = (today_ist - timedelta(days=12)).isoformat()
    bulk_download(symbols, recent_start, progress=bar, label="Daily refresh")
    set_meta("last_daily_refresh", today_ist.isoformat())
    bar.empty()
    st.success("Daily prices refreshed: " + today_ist.strftime("%d %b %Y"))
    quick = True

if update and symbols:
    bar = st.progress(0, text="Preparing bulk data update…")
    missing = [s for s in symbols if s not in init]
    if missing:
        st.info(f"First-time setup: downloading about {HISTORY_YEARS} years for {len(missing)} uncached symbols. This initial download takes longer; later updates are much quicker.")
        start = (date.today() - timedelta(days=365 * HISTORY_YEARS + 60)).isoformat()
        bulk_download(missing, start, progress=bar, label="Initial history")
    # Update recent daily bars in parallel for all selected symbols, preserving old cached history.
    recent_start = (date.today() - timedelta(days=75)).isoformat()
    bulk_download(symbols, recent_start, progress=bar, label="Recent data refresh")
    bar.empty()
    set_meta("last_daily_refresh", today_ist.isoformat())
    st.success("Historical cache and latest daily prices updated.")
    quick = True

if quick and symbols:
    with st.spinner("Loading cached data and calculating signals…"):
        cache = load_cache(symbols)
        calc = st.progress(0)
        result_df = scan_universe(symbols, cache, anchor, calc)
        st.session_state["scan_results"] = result_df
        st.session_state["last_scan"] = pd.Timestamp.now().strftime("%d %b %Y, %H:%M:%S")
        calc.empty()

if "scan_results" in st.session_state:
    df = st.session_state["scan_results"]
    buys = df[df["Status"] == "BUY"]
    waiting = df[df["Status"] == "WAITING FOR CONFIRMATION"]
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Scanned", len(df))
    c2.metric("BUY signals", len(buys))
    c3.metric("Waiting", len(waiting))
    c4.metric("Data unavailable", int((df["Status"] == "DATA UNAVAILABLE").sum()))
    st.caption(f"Last scan: {st.session_state.get('last_scan', '—')} · Daily data refresh: {get_meta('last_daily_refresh') or 'Not yet refreshed'}")
    t1, t2, t3 = st.tabs(["All stocks", "BUY signals", "Waiting"])
    with t1:
        st.dataframe(df, use_container_width=True, hide_index=True)
    with t2:
        st.dataframe(buys, use_container_width=True, hide_index=True)
    with t3:
        st.dataframe(waiting, use_container_width=True, hide_index=True)
    st.download_button("Download scan CSV", df.to_csv(index=False).encode("utf-8"),
                       "15d_sma_nifty500_scan.csv", "text/csv")
else:
    st.info("For first-time setup, click **Update data + scan**. After history is cached, use **Quick scan** for fast repeated scans.")

with st.expander("Performance and data notes"):
    st.write(f"""The scanner downloads symbols in parallel batches of {CHUNK_SIZE} and reads the cache in bulk. Once historical data is initialized, the app refreshes the latest 12 calendar days once per India date when opened; use Refresh today to force another update. Daily OHLC prices are generally updated after market close and are not real-time. The initial history warm-up needs roughly {HISTORY_YEARS} years for SMA 372. Yahoo Finance via yfinance is unofficial and may throttle or return incomplete data. Streamlit Community Cloud does not guarantee local-file persistence, so a restart can clear SQLite and require another warm-up. This daily refresh is on app access, not an unattended scheduled job. For guaranteed unattended daily refresh, use a hosted database plus a scheduled worker. Validate candle alignment and results before trading.""")
