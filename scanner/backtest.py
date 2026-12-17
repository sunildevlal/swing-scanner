"""Backtest of the 'CWA 2 Sigma Pro - Weekly Scanner' rules on Nifty 500 shares (weekly candles).
Every signal = a buy of a fixed rupee amount. Reports: Nifty 50, 100, 200, 500, Midcap 150 + Smallcap 250 (the 400 shares outside Nifty 100),
Midcap 150 and Smallcap 250 separately; a comparison; a limited-money test; and NEW rules versus the OLD rules.
Usage: python scanner/backtest.py --years 2 --amount 100000 --cost 0"""
import argparse, io, os, re
import numpy as np, pandas as pd, requests

BASE = "https://nsearchives.nseindia.com/content/indices/"
FILES = {"Nifty 50": "ind_nifty50list.csv", "Nifty 100": "ind_nifty100list.csv", "Nifty 200": "ind_nifty200list.csv", "Nifty 500": "ind_nifty500list.csv",
         "Midcap 150": "ind_niftymidcap150list.csv", "Smallcap 250": "ind_niftysmallcap250list.csv"}
BIG = "Midcap 150 + Smallcap 250 (400)"
slug = lambda k: re.sub(r"[^a-z0-9]+", "", k.lower())


def get_list(fn):
    try:
        df = pd.read_csv(io.StringIO(requests.get(BASE + fn, headers={"User-Agent": "Mozilla/5.0"}, timeout=30).text)); df["Symbol"]
    except Exception:  # NSE blocked: save the CSV in scanner/universe/ with the same file name
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "universe", fn)
        if not os.path.exists(p): return None
        df = pd.read_csv(p)
    return df


def universe():
    dfs = {k: get_list(f) for k, f in FILES.items()}
    if dfs["Nifty 500"] is None: raise SystemExit("Could not get the Nifty 500 list from NSE")
    sets = {k: set(d["Symbol"]) for k, d in dfs.items() if d is not None}
    if "Midcap 150" in sets and "Smallcap 250" in sets: sets[BIG] = sets["Midcap 150"] | sets["Smallcap 250"]
    elif "Nifty 100" in sets: sets[BIG] = sets["Nifty 500"] - sets["Nifty 100"]
    sets = {k: sets[k] for k in ["Nifty 50", "Nifty 100", "Nifty 200", "Nifty 500", BIG, "Midcap 150", "Smallcap 250"] if k in sets}
    print("Shares per group:", {k: len(v) for k, v in sets.items()})
    return dict(zip(dfs["Nifty 500"]["Symbol"], dfs["Nifty 500"]["Company Name"])), sets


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


def run_stock(w, start, a, mk=None):
    c = w.c
    up = (c.rolling(a.bb).mean() + a.mult * c.rolling(a.bb).std(ddof=0)).values
    ema = c.ewm(span=a.ema, adjust=False).mean().values
    pc = c.shift(); tr = pd.concat([w.h - w.l, (w.h - pc).abs(), (w.l - pc).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / a.atr, adjust=False).mean().values
    cv, idx = c.values, w.index; trades = []; inT = False
    for i in range(len(cv)):
        if idx[i] < start or np.isnan(up[i]) or np.isnan(ema[i]) or np.isnan(atr[i]): continue
        if not inT:
            fresh = (not a.fresh) or (i > 0 and cv[i - 1] <= up[i - 1])                     # first close above the band
            trend = (not a.trend) or (cv[i] > ema[i] and ((not a.rising) or (i >= 4 and ema[i] > ema[i - 4])))     # above the 100 EMA (and rising, in the Pro version)
            okm = (not a.mkt) or (mk is not None and bool(mk[i]))                           # market (Nifty 500) above its 50-week EMA
            if cv[i] > up[i] and fresh and trend and okm:   # BUY
                inT, entry, ei, hi = True, cv[i], i, cv[i]; trail = cv[i] - a.atrmult * atr[i]
            continue
        hi = max(hi, cv[i]); trail = max(trail, hi - a.atrmult * atr[i])
        stops = {f"{a.sl:g}% initial stop": entry * (1 - a.sl / 100), "100 EMA": ema[i], "ATR trailing stop": trail}
        if cv[i] < max(stops.values()):   # EXIT: weekly close below the active stop
            trades.append((idx[ei], entry, idx[i], cv[i], max(stops, key=stops.get))); inT = False
    if inT: trades.append((idx[ei], entry, idx[-1], cv[-1], "OPEN"))
    return trades


def backtest(data, names, a, mkt=None):
    start = pd.Timestamp.today().normalize() - pd.DateOffset(years=a.years); rows = []
    for t, d in data.items():
        w = weekly(d)
        if len(w) < a.ema + a.bb: continue
        mk = mkt.reindex(w.index, method="ffill").fillna(False).values if (a.mkt and mkt is not None) else None
        sym = t[:-3] if t.endswith(".NS") else t
        for ed, ep, xd, xp, why in run_stock(w, start, a, mk):
            pct = (xp / ep - 1) * 100 - a.cost
            rows.append(dict(symbol=sym, name=names.get(sym, ""), entry_date=ed.date(), entry_price=round(ep, 2), exit_date=xd.date(), exit_price=round(xp, 2),
                             exit_reason=why, status="OPEN" if why == "OPEN" else "CLOSED", return_pct=round(pct, 2),
                             profit_inr=round(a.amount * pct / 100), weeks_held=int((xd - ed).days / 7)))
    return pd.DataFrame(rows).sort_values("entry_date").reset_index(drop=True) if rows else pd.DataFrame()


def timeline(t, a):
    """Week by week: positions open and money invested (a position that exits that week still counts, the safe way to plan)."""
    en, ex, cl = pd.to_datetime(t.entry_date), pd.to_datetime(t.exit_date), t.status == "CLOSED"
    rows = []
    for d in pd.date_range(en.min(), ex.max(), freq="W-FRI"):
        n = int(((en <= d) & (ex >= d)).sum())
        rows.append(dict(week=d.date(), open_positions=n, money_invested_inr=round(n * a.amount), realised_profit_inr=round(t.profit_inr[cl & (ex <= d)].sum())))
    return pd.DataFrame(rows)


def metrics(t, a):
    if t.empty: return None
    cl, op = t[t.status == "CLOSED"], t[t.status == "OPEN"]; win, los = cl[cl.return_pct > 0], cl[cl.return_pct <= 0]
    tl = timeline(t, a); pk = tl.loc[tl.open_positions.idxmax()]; mx = int(pk.open_positions)
    pf = win.profit_inr.sum() / abs(los.profit_inr.sum()) if len(los) and los.profit_inr.sum() else float("nan")
    return dict(tl=tl, pk=pk, mx=mx, cl=cl, op=op, win=win, los=los, pf=pf, total=t.profit_inr.sum(), avg_open=tl.open_positions.mean())


def summarize(t, a, label):
    m = metrics(t, a)
    if not m: return f"=== {label.upper()} === no trades"
    cl, op, win, los, mx, pk, tl = m["cl"], m["op"], m["win"], m["los"], m["mx"], m["pk"], m["tl"]
    L = [f"=== {label.upper()} === last {a.years} years, today's list, weekly candles, Rs {a.amount:,.0f} per trade, round-trip cost {a.cost}%",
         f"MONEY NEEDED: at most {mx} positions were open at the same time (week of {pk.week}), so about Rs {mx * a.amount:,.0f} was invested at the peak. On average {m['avg_open']:.1f} positions (Rs {m['avg_open'] * a.amount:,.0f}) were open.",
         f"TOTAL PROFIT/LOSS: closed Rs {cl.profit_inr.sum():,.0f} + open, not yet sold, Rs {op.profit_inr.sum():,.0f} = Rs {m['total']:,.0f}, which is {m['total'] / max(mx * a.amount, 1) * 100:.1f}% on the peak money invested",
         f"Signals (all trades): {len(t)}   Closed: {len(cl)}   Still open: {len(op)}",
         f"Closed trades: wins {len(win)}, losses {len(los)}, win rate {len(win) / max(len(cl), 1) * 100:.1f}%",
         f"Average win {win.return_pct.mean():.1f}%   Average loss {los.return_pct.mean():.1f}%   Best {cl.return_pct.max():.1f}%   Worst {cl.return_pct.min():.1f}%",
         f"Average return per closed trade {cl.return_pct.mean():.2f}%   Average holding {cl.weeks_held.mean():.1f} weeks   Profit factor {m['pf']:.2f}",
         "Exit reasons: " + ", ".join(f"{k} {v}" for k, v in cl.exit_reason.value_counts().items()), "", "Top 10 winners (the shares that won):"]
    L += [f"  {r.symbol}  {r.return_pct:+.1f}%  Rs {r.profit_inr:,.0f}  ({r.entry_date} to {r.exit_date}, {r.status})" for r in t.nlargest(10, "return_pct").itertuples()]
    L += ["Top 5 losers:"] + [f"  {r.symbol}  {r.return_pct:+.1f}%  Rs {r.profit_inr:,.0f}  ({r.entry_date} to {r.exit_date}, {r.status})" for r in t.nsmallest(5, "return_pct").itertuples()]
    return "\n".join(L)


def compare(groups, a):
    rows = {}
    for k, t in groups.items():
        m = metrics(t, a)
        if not m: continue
        cl = m["cl"]
        rows[k] = {"Signals": len(t), "Closed / still open": f"{len(cl)} / {len(m['op'])}", "Win rate %": f"{len(m['win']) / max(len(cl), 1) * 100:.1f}",
                   "Average win %": f"{m['win'].return_pct.mean():.1f}", "Average loss %": f"{m['los'].return_pct.mean():.1f}", "Average return per trade %": f"{cl.return_pct.mean():.2f}",
                   "Profit factor": f"{m['pf']:.2f}", "Average weeks held": f"{cl.weeks_held.mean():.1f}",
                   "Closed profit Rs": f"{cl.profit_inr.sum():,.0f}", "Open (unrealised) Rs": f"{m['op'].profit_inr.sum():,.0f}", "TOTAL PROFIT/LOSS Rs": f"{m['total']:,.0f}",
                   "Most positions at once": m["mx"], "MONEY NEEDED AT PEAK Rs": f"{m['mx'] * a.amount:,.0f}", "Average money invested Rs": f"{m['avg_open'] * a.amount:,.0f}",
                   "Return on peak money %": f"{m['total'] / max(m['mx'] * a.amount, 1) * 100:.1f}"}
    return pd.DataFrame(rows)


def versus(runs):
    """FINAL rules against the earlier versions, group by group. runs = [(label, groups, a), ...]"""
    cols = {}
    for k in runs[0][1]:
        col = {}
        for lab, gs, a in runs:
            g = gs[k]; m = metrics(g, a)
            col.update({f"Signals ({lab})": len(g), f"Win rate % ({lab})": "-" if not m else f"{len(m['win']) / max(len(m['cl']), 1) * 100:.1f}",
                        f"Profit factor ({lab})": "-" if not m else f"{m['pf']:.2f}", f"Total profit/loss Rs ({lab})": "-" if not m else f"{m['total']:,.0f}",
                        f"Money needed at peak Rs ({lab})": "-" if not m else f"{m['mx'] * a.amount:,.0f}",
                        f"Return on peak money % ({lab})": "-" if not m else f"{m['total'] / max(m['mx'] * a.amount, 1) * 100:.1f}"})
        cols[k] = col
    labs = [r[0] for r in runs]
    return pd.DataFrame(cols).reindex([f"{n} ({l})" for n in ["Signals", "Win rate %", "Profit factor", "Total profit/loss Rs", "Money needed at peak Rs", "Return on peak money %"] for l in labs])


def limited(g, a, m):
    """Limited money: take signals in date order, but hold at most m positions at once. A signal is skipped when your money is fully used."""
    taken, active = [], []
    for r in g.sort_values(["entry_date", "symbol"]).itertuples():
        active = [x for x in active if x.exit_date >= r.entry_date]
        if len(active) < m: active.append(r); taken.append(r.Index)
    return g.loc[taken]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--years", type=float, default=2); p.add_argument("--amount", type=float, default=100000); p.add_argument("--cost", type=float, default=0.0)
    p.add_argument("--positions", default="5,10,20,30", help="limited-money tests: maximum positions held at once")
    p.add_argument("--bb", type=int, default=50); p.add_argument("--mult", type=float, default=2.0); p.add_argument("--ema", type=int, default=100)
    p.add_argument("--atr", type=int, default=14); p.add_argument("--atrmult", type=float, default=1.8); p.add_argument("--sl", type=float, default=15.0)
    a = p.parse_args(); a.fresh, a.trend, a.rising, a.mkt = False, True, False, True     # FINAL = "CWA 2 Sigma Hybrid - Clean": close above upper band and 100 EMA, Nifty 500 filter, 1.8 ATR, 15% stop
    ap = argparse.Namespace(**{**vars(a), "atrmult": 2.2, "fresh": True, "rising": True})                              # PRO = the previous version (fresh breakout, rising EMA, 2.2 ATR)
    ao = argparse.Namespace(**{**vars(a), "sl": 20.0, "trend": False, "mkt": False})                                  # ORIGINAL = first version (no filters, 20% stop)
    names, sets = universe(); per = f"{int(a.years) + 6}y"
    data = load([s + ".NS" for s in names], per)
    bm, bmn = load(["^CRSLDX"], per).get("^CRSLDX"), "Nifty 500 index"
    if bm is None or len(weekly(bm)) < 60: bm, bmn = load(["^NSEI"], per).get("^NSEI"), "Nifty 50 index (Nifty 500 data was not available)"
    mkt = None
    if bm is not None: w_ = weekly(bm); mkt = w_.c > w_.c.ewm(span=50, adjust=False).mean()
    else: a.mkt = ap.mkt = ao.mkt = False; bmn = "NOT USED (no index data)"
    t, tpro, to = backtest(data, names, a, mkt), backtest(data, names, ap, mkt), backtest(data, names, ao)
    if t.empty: print("No trades found"); return
    sp = lambda x: {k: x[x.symbol.isin(s)].reset_index(drop=True) if not x.empty else x for k, s in sets.items()}
    groups, groups_p, groups_o = sp(t), sp(tpro), sp(to)
    for k, s in sets.items(): t["in_" + slug(k)] = t.symbol.isin(s)
    os.makedirs("backtest_out", exist_ok=True)
    res = {k: metrics(g, a) for k, g in groups.items() if not g.empty}
    ret = lambda m: m["total"] / max(m["mx"] * a.amount, 1) * 100
    kb = lambda f: max(res, key=lambda k: f(res[k])); pfv = lambda m: 0 if np.isnan(m["pf"]) else m["pf"]
    V = [f"Rules tested: FINAL (CWA 2 Sigma Hybrid - Clean). Market filter benchmark: {bmn}.",
         f"Highest total profit: {kb(lambda m: m['total'])} (Rs {res[kb(lambda m: m['total'])]['total']:,.0f})",
         f"Best return on the money invested: {kb(ret)} ({ret(res[kb(ret)]):.1f}% on the peak money)",
         f"Best profit factor: {kb(pfv)} ({res[kb(pfv)]['pf']:.2f})",
         f"Least money needed: {min(res, key=lambda k: res[k]['mx'])} (Rs {min(m['mx'] for m in res.values()) * a.amount:,.0f} at the peak)"]
    lim = {}
    for m_ in [int(x) for x in a.positions.split(",")]:
        row = {}
        for k, g in groups.items():
            if g.empty: continue
            x = limited(g, a, m_); tot = x.profit_inr.sum()
            row[k] = f"Rs {tot:,.0f} ({tot / (m_ * a.amount) * 100:.1f}%), {len(x)} trades"
        lim[f"Rs {m_ * a.amount:,.0f} ({m_} positions)"] = row
    lim_df = pd.DataFrame(lim).T; cmp_ = compare(groups, a); vs = versus([('FINAL', groups, a), ('PRO', groups_p, ap), ('ORIGINAL', groups_o, ao)])
    sep = {k: summarize(g, a, f"Result if you trade only {k}") for k, g in groups.items()}
    txt = "\n".join(["=== QUICK ANSWER (this test period only, not a promise for the future) ===", *V, "",
                     "=== FINAL RULES VERSUS THE EARLIER VERSIONS (PRO = previous script, ORIGINAL = first script), group by group ===", vs.to_string(), "",
                     "=== IF YOU HAVE LESS MONEY: you can hold only a fixed number of positions at once (profit, and % return on the money set aside) ===", lim_df.to_string(), "",
                     "=== COMPARISON OF ALL GROUPS, FINAL RULES (you take every signal) ===", cmp_.to_string(), "", "\n\n".join(sep.values())])
    print(txt); open("backtest_out/summary.txt", "w", encoding="utf-8").write(txt)
    cmp_.to_csv("backtest_out/comparison.csv"); lim_df.to_csv("backtest_out/limited_money.csv"); vs.to_csv("backtest_out/new_vs_old.csv"); t.to_csv("backtest_out/trades_all.csv", index=False)
    for k, g in groups.items(): g.to_csv("backtest_out/trades_" + slug(k) + ".csv", index=False)
    tls = [timeline(g, a).set_index("week").add_suffix("_" + slug(k)) for k, g in groups.items() if not g.empty]
    tl_all = pd.concat(tls, axis=1).fillna(0).reset_index(); tl_all.to_csv("backtest_out/portfolio_timeline.csv", index=False)
    html = ("<meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><style>body{font:14px system-ui;margin:16px}table{border-collapse:collapse}"
            "td,th{border:1px solid #ccc;padding:4px 8px;text-align:right}pre{white-space:pre-wrap}div{overflow-x:auto}</style><h2>Backtest report</h2><h3>Quick answer</h3><pre>" + "\n".join(V)
            + "</pre><h3>Final rules versus earlier versions</h3><div>" + vs.to_html() + "</div><h3>If you have less money</h3><div>" + lim_df.to_html() + "</div><h3>Comparison of all groups (new rules)</h3><div>" + cmp_.to_html() + "</div>")
    for k, g in groups.items():
        if g.empty: continue
        html += f"<hr><h2>Separate result: only {k}</h2><pre>{sep[k]}</pre><h4>Profit by exit month (Rs)</h4><div>" + \
                g[g.status == 'CLOSED'].assign(month=lambda d: pd.to_datetime(d.exit_date).dt.to_period('M').astype(str)).groupby('month').profit_inr.sum().to_frame().T.to_html() + \
                "</div><h4>Positions and money invested, week by week</h4><div>" + timeline(g, a).to_html(index=False) + "</div><h4>All trades</h4><div>" + g.to_html(index=False) + "</div>"
    open("backtest_out/report.html", "w", encoding="utf-8").write(html)


if __name__ == "__main__":
    main()
