"""COUNCIL v4 (Breakout retired; entries 12-17 UTC = 8 PM-1 AM Manila, Mon-Thu; exit only by trailing stop) - 7 trader agents vote on gold (1H candles, 4H context). Designed by Akie + Claude, Dec 2026.
Tested on 4 years of Twelve Data XAU/USD (Nov 2022 - Dec 2026): designed on 2022-2024, validated on 2025, exam on 2026.
Agents: 1 Trend (4H EMA50 + slope), 2 Breakout (4H 55-candle Donchian), 3 Momentum (4H 30-candle change),
4 Structure (4H higher highs/lows), 5 Pullback (1H RSI pullback with EMA200 trend), 6 Volatility (expanding ATR, side of EMA20),
7 Session (veto: no new trades 20:00-01:00 UTC = 4-9 AM Manila).
Entry: at a 1H close when at least K of agents 1-6 point the same way (and the session agent allows).
Stop 2 ATR, then trails 4 ATR behind the best price. Exit early when net agent support drops below exit_k."""
import math, datetime as dt

def _rma(x, n):
    o = [None] * len(x)
    if len(x) < n: return o
    s = sum(x[:n]) / n; o[n - 1] = s
    for i in range(n, len(x)): s = (s * (n - 1) + x[i]) / n; o[i] = s
    return o

def _ema(x, n):
    o = []; k = 2 / (n + 1); e = None
    for v in x: e = v if e is None else e + k * (v - e); o.append(e)
    return o

def simulate(b60, C, P, sym="XAUUSDc"):
    T = [b[0] for b in b60]; H = [b[2] for b in b60]; L = [b[3] for b in b60]; Cl = [b[4] for b in b60]; N = len(b60)
    tr = [H[0] - L[0]] + [max(H[i] - L[i], abs(H[i] - Cl[i - 1]), abs(L[i] - Cl[i - 1])) for i in range(1, N)]
    A = _rma(tr, 14); A50 = _rma(tr, 50); E200 = _ema(Cl, 200); E20 = _ema(Cl, 20)
    d_ = [0.0] + [Cl[i] - Cl[i - 1] for i in range(1, N)]
    up = _rma([max(x, 0) for x in d_], 14); dn = _rma([max(-x, 0) for x in d_], 14)
    RSI = [None if up[i] is None else 100 - 100 / (1 + up[i] / max(dn[i], 1e-9)) for i in range(N)]
    # 4H candles from 1H (complete only)
    g = []
    for i in range(N):
        k = T[i].replace(hour=T[i].hour // 4 * 4, minute=0, second=0)
        if g and g[-1][0] == k: g[-1][2] = i
        else: g.append([k, i, i])
    H4 = [max(H[a:b + 1]) for _, a, b in g]; L4 = [min(L[a:b + 1]) for _, a, b in g]; C4 = [Cl[b] for _, a, b in g]
    end4 = [b for _, a, b in g]; M = len(C4); E4 = _ema(C4, 50)
    D = P.get("donchian", 55); ds = [0] * M; s = 0
    for m in range(D, M):
        if C4[m] > max(H4[m - D:m]): s = 1
        elif C4[m] < min(L4[m - D:m]): s = -1
        ds[m] = s
    pv = 3; st4 = [0] * M; hs = []; ls = []; st = 0
    for m in range(2 * pv, M):
        c = m - pv
        if H4[c] == max(H4[c - pv:c + pv + 1]): hs.append(H4[c])
        if L4[c] == min(L4[c - pv:c + pv + 1]): ls.append(L4[c])
        if len(hs) >= 2 and len(ls) >= 2:
            st = 1 if hs[-1] > hs[-2] and ls[-1] > ls[-2] else (-1 if hs[-1] < hs[-2] and ls[-1] < ls[-2] else 0)
        st4[m] = st
    sgn = lambda x: (x > 0) - (x < 0)
    K, xk, sk, tk = P.get("min_votes", 3), P.get("exit_k", 1), P.get("stop_atr", 2.0), P.get("trail_atr", 4.0)
    nh = P.get("no_entry_utc", [20, 1]); spr = C["spread"]; contract = C["usc_per_dollar_per_lot"]
    riskUsc = C["balance_usc"] * P["risk_pct"] / 100; tag = P.get("tag", "[COUNCIL]")
    names = ["Trend", "Breakout", "Momentum", "Structure", "Pullback", "Volatility"]
    events, trades = [], []; pos = 0; m = -1; e = R0 = sl = lot = 0.0; slSent = 0.0
    for i in range(N):
        while m + 1 < M and end4[m + 1] <= i: m += 1
        t = T[i]; msgs = []
        if i < 250 or m < 60 or A[i] is None or RSI[i] is None:
            continue
        v = [0] * 6
        v[0] = sgn(C4[m] - E4[m]) if sgn(E4[m] - E4[m - 3]) == sgn(C4[m] - E4[m]) else 0
        v[1] = ds[m] if P.get("use_breakout", True) else 0  # v2: Breakout agent retired (tests: smoother without it)
        v[2] = sgn(C4[m] - C4[m - 30])
        v[3] = st4[m]
        tr_ = sgn(Cl[i] - E200[i])
        v[4] = tr_ if (tr_ > 0 and 35 <= RSI[i] <= 50) or (tr_ < 0 and 50 <= RSI[i] <= 65) else 0
        v[5] = sgn(Cl[i] - E20[i]) if A50[i] and A[i] > A50[i] else 0
        tot = sum(v); h = t.hour
        sess = not ((h >= nh[0]) or (h < nh[1])) if nh[0] > nh[1] else not (nh[0] <= h < nh[1])
        ew = P.get("entry_utc")  # v3: only open new trades in this UTC window (12-17 UTC = 8 PM-1 AM Manila)
        if ew: sess = ew[0] <= h < ew[1]
        exited = False
        if pos:
            if (L[i] <= sl) if pos == 1 else (H[i] >= sl):
                pts = (sl - e) * pos - spr; r = pts / R0; usc = pts * lot * contract
                trades.append(dict(time=t, r=r, usc=usc)); pos = 0; exited = True
                msgs.append(f"{'🏁' if pts > 0 else '❌'} {tag} {'Trailed SL hit' if r > 0 else 'STOPPED'} {usc:+.0f} USC ({r:+.1f}R)")
            elif P.get("agent_exit", True) and tot * pos < xk:
                pts = (Cl[i] - e) * pos - spr; r = pts / R0; usc = pts * lot * contract
                trades.append(dict(time=t, r=r, usc=usc)); pos = 0; exited = True
                msgs.append(f"{'🏁' if pts > 0 else '❌'} {tag} CLOSE NOW - agents no longer agree, ~{Cl[i]:.2f} {usc:+.0f} USC ({r:+.1f}R)")
            else:
                ns = (H[i] - tk * A[i]) if pos == 1 else (L[i] + tk * A[i])
                sl = max(sl, ns) if pos == 1 else min(sl, ns)
                if abs(sl - slSent) >= 0.5 * A[i]:
                    msgs.append(f"🔒 {tag} Move SL to {sl:.2f}"); slSent = sl
        if P.get("no_friday") and t.weekday() == 4: sess = False  # v4: no new trades on Fridays (NFP + weekend gaps)
        if not pos and not exited and sess and abs(tot) >= K:
            d = sgn(tot); R0 = sk * A[i]
            lot = math.floor(riskUsc / ((R0 + spr) * contract) * 100 + 1e-9) / 100
            lot = min(P.get("max_lot", 1.0), lot)
            note = ""
            if lot < 0.01 and P.get("watch"):
                lot = 0.01; note = f" - {100 * (R0 + spr) * contract * 0.01 / C['balance_usc']:.1f}% of balance, over your limit"
            if P.get("no_lot"): lot = max(lot, 0.01)
            if lot >= 0.01:
                pos = d; e = Cl[i]; sl = e - d * R0; slSent = sl
                why = ", ".join(n for n, x in zip(names, v) if x == d)
                msgs.append(f"{'🟢' if d == 1 else '🔴'} {tag} {'BUY' if d == 1 else 'SELL'} NOW {sym} ~{e:.2f}\n"
                            f"Agents for ({abs(tot)}/{6 if P.get("use_breakout", True) else 5}): {why}\n"
                            + (f"Size: {P['risk_pct']:g}% risk, stop {R0:.2f} away (use your broker's lot calculator)\n" if P.get("no_lot") else f"{lot:.2f} lot (risk ~{lot * (R0 + spr) * contract:.0f} USC{note})\n") +
                            f"SL {sl:.2f} (trails {tk:g} ATR - follow 🔒 updates)\nTP: none - exit only when the trailed SL is hit")
        if msgs: events.append((t, "\n\n".join(msgs)))
    return events, trades

def run_council(b60, C, sym):
    return simulate(b60, C, C["council"], sym)
