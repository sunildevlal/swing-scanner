"""Backtest of the 'Weekly shares selection' indicator on Nifty 500 (weekly candles).
Every signal is counted as a buy of a fixed rupee amount. Usage:
  python scanner/backtest.py --years 2 --amount 100000 --cost 0
Writes backtest_out/ (trades.csv, monthly.csv, summary.txt, report.html)."""
import argparse, io, os
import numpy as np, pandas as pd, requests

URL = "https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv"


def universe():
    try:
        df = pd.read_csv(io.StringIO(requests.get(URL, headers={"User-Agent": "Mozilla/5.0"}, timeout=30).text)); df["Symbol"]
    except Exception:  # NSE blocked: save the CSV as scanner/universe/ind_nifty500list.csv
        df = pd.read_csv(os.path.join(os.path.dirname(os.path.abspath(__file__)), "universe", "ind_nifty500list.csv"))
    return dict(zip(df["Symbol"], df["Company Name"]))


def load(tickers, period):
    import yfinance as yf
    out, ren = {}, {"Open": "o", "High": "h", "Low": "l", "Close": "c", "Volume": "v"}
    for i in range(0, len(tickers), 100):
        b = tickers[i:i + 100]
        d = yf.download(b, period=period, auto_adjust=True, group_by="ticker", progress=False, threads=True)
        for t in b:
            try:
                x = (d[t] if isinstance(d.columns, pd.MultiIndex) else d)[list(ren)].dropna().rename(columns=ren)
                if len(x): out[t] = x
            except Exception: pass
    return out


def weekly(d):
    w = d.resample("W-FRI").agg({"o": "first", "h": "max", "l": "min", "c": "last", "v": "sum"}).dropna()
    if len(w) and w.index[-1] > d.index[-1] and pd.Timestamp.today().normalize() <= w.index[-1]:
        w = w.iloc[:-1]   # the current week is not finished: the indicator works on closed weekly candles
    return w


def run_stock(w, start, a):
    c = w.c
    up = (c.rolling(a.bb).mean() + a.mult * c.rolling(a.bb).std(ddof=0)).values
    ema = c.ewm(span=a.ema, adjust=False).mean().values
    pc = c.shift(); tr = pd.concat([w.h - w.l, (w.h - pc).abs(), (w.l - pc).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / a.atr, adjust=False).mean().values
    cv, idx = c.values, w.index; trades = []; inT = False
    for i in range(len(cv)):
        if idx[i] < start or np.isnan(up[i]) or np.isnan(ema[i]) or np.isnan(atr[i]): continue
        if not inT:
            if cv[i] > up[i]:   # BUY: weekly close above the upper Bollinger band
                inT, entry, ei, hi = True, cv[i], i, cv[i]; trail = cv[i] - a.atrmult * atr[i]
            continue
        hi = max(hi, cv[i]); trail = max(trail, hi - a.atrmult * atr[i])
        stops = {"20% initial stop": entry * (1 - a.sl / 100), "100 EMA": ema[i], "ATR trailing stop": trail}
        active = max(stops.values())
        if cv[i] < active:      # EXIT: weekly close below the active stop
            trades.append((idx[ei], entry, idx[i], cv[i], max(stops, key=stops.get))); inT = False
    if inT: trades.append((idx[ei], entry, idx[-1], cv[-1], "OPEN"))
    return trades


def backtest(data, names, a):
    start = pd.Timestamp.today().normalize() - pd.DateOffset(years=a.years); rows = []
    for t, d in data.items():
        w = weekly(d)
        if len(w) < a.ema + a.bb: continue
        sym = t[:-3] if t.endswith(".NS") else t
        for ed, ep, xd, xp, why in run_stock(w, start, a):
            pct = (xp / ep - 1) * 100 - a.cost
            rows.append(dict(symbol=sym, name=names.get(sym, ""), entry_date=ed.date(), entry_price=round(ep, 2), exit_date=xd.date(), exit_price=round(xp, 2),
                             exit_reason=why, status="OPEN" if why == "OPEN" else "CLOSED", return_pct=round(pct, 2),
                             profit_inr=round(a.amount * pct / 100), weeks_held=int((xd - ed).days / 7)))
    return pd.DataFrame(rows).sort_values("entry_date").reset_index(drop=True) if rows else pd.DataFrame()


def summarize(t, a):
    cl, op = t[t.status == "CLOSED"], t[t.status == "OPEN"]
    win, los = cl[cl.return_pct > 0], cl[cl.return_pct <= 0]
    ev = sorted([(r.entry_date, -1) for r in t.itertuples()] + [(r.exit_date, 1) for r in t.itertuples() if r.status == "CLOSED"])
    cur = mx = 0
    for _, dlt in ev: cur -= dlt; mx = max(mx, cur)
    pf = win.profit_inr.sum() / abs(los.profit_inr.sum()) if len(los) and los.profit_inr.sum() else float("nan")
    L = [f"BACKTEST: last {a.years} years, Nifty 500 (today's list), weekly candles, Rs {a.amount:,.0f} per trade, round-trip cost {a.cost}%",
         f"Signals (all trades): {len(t)}   Closed: {len(cl)}   Still open: {len(op)}",
         f"Closed trades: wins {len(win)}, losses {len(los)}, win rate {len(win) / max(len(cl), 1) * 100:.1f}%",
         f"Average win {win.return_pct.mean():.1f}%   Average loss {los.return_pct.mean():.1f}%   Best {cl.return_pct.max():.1f}%   Worst {cl.return_pct.min():.1f}%",
         f"Average return per closed trade {cl.return_pct.mean():.2f}%   Average holding {cl.weeks_held.mean():.1f} weeks",
         f"Closed profit: Rs {cl.profit_inr.sum():,.0f}   Profit factor {pf:.2f}",
         f"Open trades, unrealised: Rs {op.profit_inr.sum():,.0f}   Total incl. open: Rs {t.profit_inr.sum():,.0f}",
         f"Most positions open at once: {mx} (about Rs {mx * a.amount:,.0f} of capital if you took every signal)",
         "Exit reasons: " + ", ".join(f"{k} {v}" for k, v in cl.exit_reason.value_counts().items()), "", "Top 10 winners:"]
    L += [f"  {r.symbol}  {r.return_pct:+.1f}%  Rs {r.profit_inr:,.0f}  ({r.entry_date} to {r.exit_date}, {r.status})" for r in t.nlargest(10, "return_pct").itertuples()]
    L += ["", "Top 10 losers:"] + [f"  {r.symbol}  {r.return_pct:+.1f}%  Rs {r.profit_inr:,.0f}  ({r.entry_date} to {r.exit_date}, {r.status})" for r in t.nsmallest(10, "return_pct").itertuples()]
    return "\n".join(L)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--years", type=float, default=2); p.add_argument("--amount", type=float, default=100000); p.add_argument("--cost", type=float, default=0.0)
    p.add_argument("--bb", type=int, default=50); p.add_argument("--mult", type=float, default=2.0); p.add_argument("--ema", type=int, default=100)
    p.add_argument("--atr", type=int, default=14); p.add_argument("--atrmult", type=float, default=1.8); p.add_argument("--sl", type=float, default=20.0)
    a = p.parse_args(); names = universe()
    data = load([s + ".NS" for s in names], f"{int(a.years) + 6}y")
    t = backtest(data, names, a)
    if t.empty: print("No trades found"); return
    os.makedirs("backtest_out", exist_ok=True); txt = summarize(t, a); print(txt)
    t.to_csv("backtest_out/trades.csv", index=False); open("backtest_out/summary.txt", "w", encoding="utf-8").write(txt)
    cl = t[t.status == "CLOSED"].copy(); cl["month"] = pd.to_datetime(cl.exit_date).dt.to_period("M").astype(str)
    m = cl.groupby("month").agg(trades=("symbol", "count"), wins=("return_pct", lambda s: int((s > 0).sum())), profit_inr=("profit_inr", "sum")).reset_index()
    m["cumulative_inr"] = m.profit_inr.cumsum(); m.to_csv("backtest_out/monthly.csv", index=False)
    html = ("<meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><style>body{font:14px system-ui;margin:16px}table{border-collapse:collapse}"
            "td,th{border:1px solid #ccc;padding:4px 8px;text-align:right}pre{white-space:pre-wrap}</style><h2>Backtest report</h2><pre>" + txt + "</pre><h3>Monthly (by exit month)</h3>"
            + m.to_html(index=False) + "<h3>All trades</h3>" + t.to_html(index=False))
    open("backtest_out/report.html", "w", encoding="utf-8").write(html)


if __name__ == "__main__":
    main()
