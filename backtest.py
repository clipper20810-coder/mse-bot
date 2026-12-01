"""Backtest HA Ladder v12 and MSE Scalp v1.3 on ~5000 candles of Twelve Data history and post the results to Telegram.
Run from GitHub: Actions -> HA backtest -> Run workflow.
Weekly levels are OFF in the backtest (old weeks had different levels); swing zones only.
"""
import copy, datetime as dt, json, os, sys
import requests
import mse_bot as M
from ha_strategy import simulate
import alr_strategy as ALR

SYMBOL = os.environ.get("BT_SYMBOL") or M.C["data_symbol"]
TF = os.environ.get("BT_TF") or M.C["ha"]["timeframe"]
STRAT = (os.environ.get("BT_STRAT") or "BOTH").upper()


def fetch_many(interval, minutes, chunks):
    """Page back in time with end_date to get more than 5000 candles."""
    out, end = [], None
    for _ in range(chunks):
        p = dict(symbol=SYMBOL, interval=interval, outputsize=5000, timezone="UTC", apikey=M.TD_KEY)
        if end: p["end_date"] = end
        r = requests.get("https://api.twelvedata.com/time_series", params=p, timeout=60).json()
        if r.get("status") != "ok":
            break
        vals = r["values"]
        for v in vals:
            t = dt.datetime.strptime(v["datetime"][:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.timezone.utc)
            out.append((t, float(v["open"]), float(v["high"]), float(v["low"]), float(v["close"])))
        oldest = min(dt.datetime.strptime(v["datetime"][:19], "%Y-%m-%d %H:%M:%S") for v in vals)
        end = (oldest - dt.timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")
        if len(vals) < 5000:
            break
    now = dt.datetime.now(dt.timezone.utc)
    out = sorted({b[0]: b for b in out if b[0] + dt.timedelta(minutes=minutes) <= now}.values())
    return out


def stats(trades):
    n = len(trades)
    if n == 0:
        return dict(n=0, w=0, l=0, usc=0, r=0, dd=0, streak=0)
    w = sum(1 for t in trades if t["usc"] > 0)
    eq = peak = dd = 0.0
    streak = cur = 0
    for t in trades:
        eq += t["usc"]; peak = max(peak, eq); dd = max(dd, peak - eq)
        cur = cur + 1 if t["usc"] <= 0 else 0; streak = max(streak, cur)
    return dict(n=n, w=w, l=n - w, usc=sum(t["usc"] for t in trades), r=sum(t["r"] for t in trades), dd=dd, streak=streak)


def line(name, s):
    return f"{name:<16} {s['n']:>3}tr {s['w']}W/{s['l']}L {s['usc']:+7.0f} USC {s['r']:+6.1f}R  DD {s['dd']:.0f}  LS {s['streak']}"


def ha_report(bars, b60):
    base = copy.deepcopy(M.C["ha"]); base["use_weekly"] = False
    tests = [("DEFAULT", {})]
    tests += [(f"TP {r}R", {"max_r": r}) for r in (3, 4, 6, 8) if r != base["max_r"]]
    tests += [("Trail OFF" if base["trail"] else "Trail ON", {"trail": not base["trail"]})]
    tests += [("1H trend OFF", {"trend": False}), ("Room OFF", {"room": False}), ("Trend+Room OFF", {"trend": False, "room": False}),
              ("Wick 0.3", {"wick_min": 0.3}), ("Wick 0.5", {"wick_min": 0.5}), ("London only", {"sessions": "London only"}), ("NY only", {"sessions": "NY only"})]
    out = []
    for name, ch in tests:
        _, trades = simulate(bars, b60, M.C, dict(base, **ch), messages=False)
        out.append(line(name, stats(trades)) + halves(trades, bars))
    span = f"{bars[0][0]:%b %d} - {bars[-1][0]:%b %d}"
    return (f"🧪 HA v12 backtest {SYMBOL} {TF} | {span} | {len(bars)} candles\n"
            f"Default: TP {base['max_r']}R, trail {'on' if base['trail'] else 'off'}, risk {base['risk_pct']}%\n\n" + "\n".join(out))


def mse_report(b5, b15, b60):
    riskUsc = M.C["balance_usc"] * M.C["risk_pct"] / 100
    base = copy.deepcopy(M.C)
    tests = [("DEFAULT", {}), ("Follow 15m", {"direction_mode": "Follow 15m internal"}), ("No prem/disc", {"use_premium_discount": False}),
             ("TP 3R", {"tp_r": 3.0}), ("TP 1.5R", {"tp_r": 1.5, "min_rr": 1.5}), ("Zone middle", {"entry_at": "Zone middle"}),
             ("All sessions", {"session_utc": ["00:00", "23:59"]}), ("Follow15+NoPD", {"direction_mode": "Follow 15m internal", "use_premium_discount": False})]
    out = []
    for name, ch in tests:
        M.C.clear(); M.C.update(copy.deepcopy(base)); M.C.update(ch); M.C["balance_usc"] = 1e7
        _, _, status = M.run(b5, b15, b60)
        trades = [dict(time=t["time"], r=t["r"], usc=t["r"] * riskUsc) for t in status["trades"]]
        out.append(line(name, stats(trades)) + halves(trades, b5))
    M.C.clear(); M.C.update(base)
    span = f"{b5[0][0]:%b %d} - {b5[-1][0]:%b %d}"
    return (f"🧪 MSE v1.3 backtest {SYMBOL} 5m | {span} | {len(b5)} candles\n"
            f"Default: A+ only, prem/disc on, TP {base['tp_r']}R, London only. Every signal counted (no lot limit). USC = R x {base['risk_pct']}%\n\n" + "\n".join(out))


def alr_report(b5):
    tests = [("DEFAULT", {}), ("Min 1.5R", {"min_rr": 1.5}), ("Min 3R", {"min_rr": 3.0}), ("Fixed 2R TP", {"tp_mode": "Fixed", "fixed_r": 2.0, "min_rr": 2.0}),
             ("Asia only", {"pools": "Asia only"}), ("Prev day only", {"pools": "Prev day only"}), ("London only", {"kz": "London only"}),
             ("NY only", {"kz": "NY only"}), ("CHoCH in 6", {"arm_bars": 6}), ("CHoCH in 24", {"arm_bars": 24}), ("Max SL 2 ATR", {"max_sl_atr": 2.0})]
    out = []
    for name, ch in tests:
        _, trades = ALR.simulate(b5, M.C, dict(ch, ignore_lot=True), messages=False)
        rk = M.C["balance_usc"] * 0.01
        trades = [dict(t, usc=t["r"] * rk) for t in trades]
        out.append(line(name, stats(trades)) + halves(trades, b5))
    span = f"{b5[0][0]:%b %d} - {b5[-1][0]:%b %d}"
    return (f"🧪 ALR backtest {SYMBOL} 5m | {span} | {len(b5)} candles\n"
            f"Default: Asia + prev-day pools, London+NY KZ, sweep + CHoCH, TP opposite pool (min 2R)\nEvery signal counted (no lot limit). USC = R x 1% of your balance.\n\n" + "\n".join(out))


def halves(trades, bars):
    mid = bars[len(bars) // 2][0]
    a = sum(t["usc"] for t in trades if t["time"] < mid); b = sum(t["usc"] for t in trades if t["time"] >= mid)
    return f" | halves {a:+.0f}/{b:+.0f}"


def main():
    M.C["data_symbol"] = SYMBOL
    b15 = fetch_many("15min", 15, 1)
    b60 = fetch_many("1h", 60, 1)
    msgs = []
    if STRAT in ("HA", "BOTH", "ALL"):
        msgs.append(ha_report(b15, b60))
    b5 = fetch_many("5min", 5, 3) if STRAT in ("MSE", "BOTH", "ALR", "ALL") else None
    if STRAT in ("MSE", "BOTH", "ALL"):
        msgs.append(mse_report(b5, b15, b60))
    if STRAT in ("ALR", "ALL"):
        msgs.append(alr_report(b5))
    for m in msgs:
        m += "\n\nEach line: trades W/L, USC, R, DD = worst drop (USC), LS = longest losing streak, halves = 1st/2nd half USC."
        print(m)
        M.tg(m)


if __name__ == "__main__":
    main()
