import time
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import streamlit as st
import yfinance as yf

APP_DIR = Path(__file__).parent
DB_PATH = APP_DIR / "scanner_cache.sqlite"
DEFAULT_SYMBOLS = """RELIANCE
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

def init_db():
    with sqlite3.connect(DB_PATH) as con:
        con.execute("""CREATE TABLE IF NOT EXISTS scan_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT, run_at TEXT NOT NULL,
            symbol TEXT NOT NULL, status TEXT NOT NULL, last_close REAL,
            bar_date TEXT, setup_date TEXT, signal_date TEXT, note TEXT)""")
        con.execute("""CREATE TABLE IF NOT EXISTS daily_cache (
            symbol TEXT NOT NULL, trade_date TEXT NOT NULL,
            open REAL, high REAL, low REAL, close REAL, volume REAL,
            PRIMARY KEY(symbol, trade_date))""")

def safe_float(x):
    try:
        v = float(x)
        return v if np.isfinite(v) else None
    except Exception:
        return None

def cache_daily(symbol, df):
    if df is None or df.empty:
        return
    rows = [(symbol, pd.Timestamp(idx).strftime("%Y-%m-%d"),
             safe_float(r.get("Open")), safe_float(r.get("High")),
             safe_float(r.get("Low")), safe_float(r.get("Close")),
             safe_float(r.get("Volume"))) for idx, r in df.iterrows()]
    with sqlite3.connect(DB_PATH) as con:
        con.executemany("""INSERT OR REPLACE INTO daily_cache
            (symbol, trade_date, open, high, low, close, volume)
            VALUES (?, ?, ?, ?, ?, ?, ?)""", rows)

def read_cache(symbol):
    with sqlite3.connect(DB_PATH) as con:
        df = pd.read_sql_query(
            "SELECT trade_date, open, high, low, close, volume FROM daily_cache WHERE symbol=? ORDER BY trade_date",
            con, params=(symbol,))
    if df.empty:
        return pd.DataFrame()
    df["trade_date"] = pd.to_datetime(df["trade_date"])
    df = df.set_index("trade_date")
    df.columns = ["Open", "High", "Low", "Close", "Volume"]
    return df

def fetch_daily(symbol, years=20, pause=0.15):
    yf_symbol = symbol if "." in symbol else f"{symbol}.NS"
    start = (date.today() - timedelta(days=365 * years + 30)).isoformat()
    try:
        raw = yf.Ticker(yf_symbol).history(start=start, interval="1d",
                                            auto_adjust=False, actions=False)
        if raw is not None and not raw.empty:
            raw = raw[["Open", "High", "Low", "Close", "Volume"]].copy()
            idx = pd.to_datetime(raw.index)
            if idx.tz is not None:
                idx = idx.tz_localize(None)
            raw.index = idx.normalize()
            raw = raw[~raw.index.duplicated(keep="last")].sort_index()
            cache_daily(symbol, raw)
        time.sleep(pause)
    except Exception:
        pass
    return read_cache(symbol)

def make_15d_bars(daily, anchor):
    if daily.empty:
        return pd.DataFrame()
    return daily.sort_index().resample(
        "15D", origin=pd.Timestamp(anchor), label="right", closed="right"
    ).agg({"Open":"first","High":"max","Low":"min","Close":"last","Volume":"sum"}).dropna(
        subset=["Open","High","Low","Close"])

def evaluate(bars, periods):
    if bars.empty:
        return None
    x = bars.copy()
    for p in periods:
        x[f"SMA {p}"] = x["Low"].rolling(p, min_periods=p).mean()
    cols = [f"SMA {p}" for p in periods]
    valid = x[cols].notna().all(axis=1)
    below_any = pd.Series(False, index=x.index)
    for c in cols:
        below_any |= x["Close"] < x[c]
    above_all = x[cols].lt(x["Close"], axis=0).all(axis=1) & valid

    armed, setup_date, latest_signal = False, None, None
    events = []
    for dt in x.index:
        if not valid.loc[dt]:
            continue
        if armed:
            if bool(above_all.loc[dt]):
                latest_signal = dt
                events.append((dt, setup_date, float(x.loc[dt, "Close"])))
                armed, setup_date = False, None
        elif bool(below_any.loc[dt]):
            armed, setup_date = True, dt

    valid_dates = x.index[valid]
    if len(valid_dates) == 0:
        return {"status":"INSUFFICIENT DATA","bars":x,"signals":events,
                "setup_date":None,"signal_date":None,"last_date":None}
    last_date = valid_dates[-1]
    status = ("BUY" if latest_signal == last_date else
              "WAITING FOR CONFIRMATION" if armed else
              "SETUP ARMED" if bool(below_any.loc[last_date]) else "NO ACTIVE SETUP")
    return {"status":status,"bars":x,"signals":events,"setup_date":setup_date,
            "signal_date":latest_signal,"last_date":last_date,
            "last_close":float(x.loc[last_date,"Close"]),"armed":armed}

def normalize_symbols(raw):
    out = []
    for item in raw.replace(",", "\n").replace(";", "\n").splitlines():
        s = item.strip().upper().replace(".NS", "")
        if s and s not in out:
            out.append(s)
    return out

init_db()
st.title("📈 15D SMA Bullish Reversal Scanner")
st.caption("NSE equities · 15-calendar-day bars · SMA source: Low")
with st.sidebar:
    st.header("Scanner settings")
    universe = st.radio("Stock universe", ["Nifty 50 starter list","Custom symbols","Upload CSV"])
    if universe == "Nifty 50 starter list":
        symbol_text = DEFAULT_SYMBOLS
    elif universe == "Custom symbols":
        symbol_text = st.text_area("NSE symbols (comma or newline separated)",
                                   "RELIANCE, HDFCBANK, INFY, TCS", height=160)
    else:
        uploaded = st.file_uploader("CSV with a symbol column (or first column)", type=["csv"])
        symbol_text = ""
        if uploaded:
            try:
                frame = pd.read_csv(uploaded)
                col = next((c for c in frame.columns if c.lower()=="symbol"), frame.columns[0])
                symbol_text = "\n".join(frame[col].dropna().astype(str))
            except Exception as e:
                st.error(f"Could not read CSV: {e}")
    anchor = st.date_input("15D bucket anchor date", value=date(1970,1,1),
        help="The anchor controls 15-calendar-day bucket alignment. Validate against your chart.")
    years = st.selectbox("Daily history to fetch", [16,18,20,25], index=2)
    refresh = st.checkbox("Refresh Yahoo Finance data", value=True)
    scan = st.button("🔎 Run scanner", type="primary", use_container_width=True)
    st.caption("SMA periods: 6 · 11 · 23 · 46 · 93 · 186 · 372")

symbols = normalize_symbols(symbol_text)
periods = [6,11,23,46,93,186,372]
if scan:
    if not symbols:
        st.error("Add at least one symbol.")
    else:
        results, progress = [], st.progress(0)
        status_box = st.empty()
        run_at = pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S")
        for i, symbol in enumerate(symbols):
            status_box.write(f"Scanning {symbol} ({i+1}/{len(symbols)})…")
            daily = fetch_daily(symbol, years) if refresh else read_cache(symbol)
            if daily.empty:
                results.append({"Symbol":symbol,"Status":"DATA UNAVAILABLE",
                    "Close":None,"15D candle":None,"Setup date":None,"Signal date":None,
                    "Note":"No cached or downloaded daily data"})
            else:
                bars = make_15d_bars(daily, anchor)
                # Only use buckets whose right boundary has passed; latest bucket can be partial.
                completed = bars.loc[bars.index < pd.Timestamp.now().normalize()]
                r = evaluate(completed, periods)
                if r is None or r.get("last_date") is None:
                    results.append({"Symbol":symbol,"Status":"INSUFFICIENT DATA",
                        "Close":None,"15D candle":None,"Setup date":None,"Signal date":None,
                        "Note":f"Need at least {max(periods)} valid 15D bars"})
                else:
                    sd, sigd = r.get("setup_date"), r.get("signal_date")
                    results.append({"Symbol":symbol,"Status":r["status"],
                        "Close":r.get("last_close"),"15D candle":r["last_date"].strftime("%Y-%m-%d"),
                        "Setup date":sd.strftime("%Y-%m-%d") if sd is not None else None,
                        "Signal date":sigd.strftime("%Y-%m-%d") if sigd is not None else None,
                        "Note":""})
                    with sqlite3.connect(DB_PATH) as con:
                        con.execute("""INSERT INTO scan_runs
                            (run_at,symbol,status,last_close,bar_date,setup_date,signal_date,note)
                            VALUES (?,?,?,?,?,?,?,?)""",
                            (run_at,symbol,r["status"],r.get("last_close"),
                             r["last_date"].strftime("%Y-%m-%d"),
                             sd.strftime("%Y-%m-%d") if sd is not None else None,
                             sigd.strftime("%Y-%m-%d") if sigd is not None else None,""))
            progress.progress((i+1)/len(symbols))
        st.session_state["scan_results"] = pd.DataFrame(results)
        st.session_state["last_run"] = run_at
        status_box.success(f"Completed: {len(symbols)} symbols processed.")

if "scan_results" in st.session_state:
    df = st.session_state["scan_results"].copy()
    st.caption(f"Last scan: {st.session_state.get('last_run','—')}")
    buy, waiting = df[df.Status=="BUY"], df[df.Status=="WAITING FOR CONFIRMATION"]
    a,b,c,d = st.columns(4)
    a.metric("Stocks scanned",len(df)); b.metric("BUY signals",len(buy))
    c.metric("Waiting setups",len(waiting))
    d.metric("Data unavailable",int((df.Status=="DATA UNAVAILABLE").sum()))
    t1,t2,t3 = st.tabs(["All results","BUY signals","Waiting setups"])
    with t1: st.dataframe(df,use_container_width=True,hide_index=True)
    with t2: st.dataframe(buy,use_container_width=True,hide_index=True)
    with t3: st.dataframe(waiting,use_container_width=True,hide_index=True)
    st.download_button("Download CSV",df.to_csv(index=False).encode("utf-8"),
                       "15d_sma_scan_results.csv","text/csv")
else:
    st.info("Choose a stock universe and click Run scanner.")
    st.markdown("""**Signal rules**
    1. A completed 15D candle closes below at least one of the seven SMAs.
    2. A later completed 15D candle closes above all seven SMAs.
    3. One BUY event is recorded, then the setup resets.
    """)
with st.expander("Data and calculation notes"):
    st.write("""Daily OHLC data is aggregated into 15-calendar-day buckets using the selected anchor.
    SMAs use each 15D candle LOW. The scanner excludes the latest in-progress bucket.
    SMA 372 requires roughly 15 years of history. Yahoo Finance via yfinance is unofficial,
    may be throttled or incomplete, and is not an exchange-licensed feed. Validate candle
    boundaries and values against your chart before using signals.""")
