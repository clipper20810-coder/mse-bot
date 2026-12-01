"""Backtest HA Ladder v12 on ~5000 candles of Twelve Data history and post the results to Telegram.
Run from GitHub: Actions -> HA backtest -> Run workflow.
Weekly levels are OFF in the backtest (old weeks had different levels); swing zones only.
"""
import copy, datetime as dt, json, os, sys
import mse_bot as M
from ha_strategy import simulate

SYMBOL = os.environ.get("BT_SYMBOL") or M.C["data_symbol"]
TF = os.environ.get("BT_TF") or M.C["ha"]["timeframe"]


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


def main():
    minutes = int(TF.replace("min", "").replace("h", "")) * (60 if "h" in TF else 1)
    M.C["data_symbol"] = SYMBOL
    bars = M.fetch(TF, minutes, 5000)
    b60 = M.fetch("1h", 60, 5000)
    base = copy.deepcopy(M.C["ha"]); base["use_weekly"] = False
    tests = [("DEFAULT", {})]
    tests += [(f"TP {r}R", {"max_r": r}) for r in (3, 4, 6, 8) if r != base["max_r"]]
    tests += [("Trail OFF" if base["trail"] else "Trail ON", {"trail": not base["trail"]})]
    tests += [("1H trend OFF", {"trend": False}), ("Room OFF", {"room": False}),
              ("Close 96", {"max_hold": 96}), ("Wick 0.3", {"wick_min": 0.3}), ("Wick 0.5", {"wick_min": 0.5}),
              ("London only", {"sessions": "London only"}), ("NY only", {"sessions": "NY only"})]
    out, half = [], None
    for name, ch in tests:
        P = dict(base, **ch)
        _, trades = simulate(bars, b60, M.C, P, messages=False)
        out.append(line(name, stats(trades)))
        if name == "DEFAULT":
            mid = bars[len(bars) // 2][0]
            half = (stats([t for t in trades if t["time"] < mid]), stats([t for t in trades if t["time"] >= mid]))
    span = f"{bars[0][0]:%b %d} - {bars[-1][0]:%b %d}"
    msg = (f"🧪 HA v12 backtest {SYMBOL} {TF} | {span} | {len(bars)} candles\n"
           f"Default: TP {base['max_r']}R, trail {'on' if base['trail'] else 'off'}, risk {base['risk_pct']}%, bal {M.C['balance_usc']}\n\n"
           + "\n".join(out)
           + "\n\nDefault split in half (is it consistent?):\n" + line("1st half", half[0]) + "\n" + line("2nd half", half[1])
           + "\n\nDD = worst drop from peak (USC), LS = longest losing streak. Weekly levels off.")
    print(msg)
    M.tg(msg)


if __name__ == "__main__":
    main()
