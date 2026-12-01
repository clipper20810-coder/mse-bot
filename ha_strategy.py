"""HA Ladder v12 - Python port (final tested settings).
Entry: candle wicks into support/resistance and closes back out, wick >= 40% of candle, green for longs /
red for shorts. London + NY only. 1H trend (close vs EMA50, last closed 1H candle). Room to the next
opposite zone >= 1.5R. SL past the zone (min 1 ATR, skip if > 4 ATR).
Exit: as many orders as fit your risk % (max 6, 0.01 lot min). TPs spread evenly up to max_r
(2 orders -> 2.5R + 5R at max_r 5). Trail: each TP hit moves SL (TP1 -> entry, TP2 -> TP1 ...).
Leftovers close after max_hold candles.
"""
import bisect, datetime as dt, math

UTC = dt.timezone.utc
PH = dt.timezone(dt.timedelta(hours=8))


def rma(x, n):
    out, prev = [None] * len(x), None
    for i in range(len(x)):
        if i == n - 1:
            prev = sum(x[:n]) / n
        elif i >= n:
            prev = (prev * (n - 1) + x[i]) / n
        out[i] = prev
    return out


def ema(x, n):
    out, a, prev = [None] * len(x), 2 / (n + 1), None
    for i, v in enumerate(x):
        if i == n - 1:
            prev = sum(x[:n]) / n
        elif i >= n:
            prev = a * v + (1 - a) * prev
        out[i] = prev
    return out


def simulate(bars, b60, C, P, sym="XAUUSDc", messages=True):
    """Returns (events, trades). trades = list of dicts with time, usc, r."""
    O = [b[1] for b in bars]; H = [b[2] for b in bars]; L = [b[3] for b in bars]; Cl = [b[4] for b in bars]
    T = [b[0] for b in bars]; N = len(bars)
    tr = [H[0] - L[0]] + [max(H[i] - L[i], abs(H[i] - Cl[i - 1]), abs(L[i] - Cl[i - 1])) for i in range(1, N)]
    atr = rma(tr, 14)
    t60 = [b[0] for b in b60]; c60 = [b[4] for b in b60]; e60 = ema(c60, 50)
    piv = P["pivot"]; tag = "[HA]"; fp = lambda x: f"{x:.2f}"
    levels = [x for x in P.get("weekly_levels", []) if x > 0] if P.get("use_weekly", True) else []
    news = [dt.datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=PH) for s in C.get("news_ph_time", [])]
    contract, spr = C["usc_per_dollar_per_lot"], C["spread"]
    riskUsc = C["balance_usc"] * P["risk_pct"] / 100
    maxR, nMax, trail = P["max_r"], P["max_orders"], P["trail"]
    s1B = s1T = s2B = s2T = r1B = r1T = r2B = r2T = None
    pos = 0; aE = aSL = aD = aStep = None; aN = 0; aLot = 0.0; aBar = 0; hit = 0; real = 0.0
    events, trades = [], []
    for i in range(piv * 2 + 15, N):
        t, o, h, l, c, a = T[i], O[i], H[i], L[i], Cl[i], atr[i]
        if a is None:
            continue
        buf = P["sl_buffer_atr"] * a
        tt = t.time()
        inLon = dt.time(7) <= tt < dt.time(16)
        inNY = dt.time(13) <= tt < dt.time(22)
        m = P["sessions"]
        sessOk = m == "All" or (m == "London + NY" and (inLon or inNY)) or (m == "London only" and inLon) or (m == "NY only" and inNY)
        inNews = any(abs((t - nt).total_seconds()) <= C.get("news_block_min", 15) * 60 for nt in news)
        # 1H trend from last CLOSED 1H candle
        ep = int(t.timestamp()) // 3600 * 3600
        k = bisect.bisect_left(t60, dt.datetime.fromtimestamp(ep, UTC)) - 1
        trendUp = k >= 0 and e60[k] is not None and c60[k] > e60[k]
        trendDn = k >= 0 and e60[k] is not None and c60[k] < e60[k]
        # zones
        j = i - piv
        plv = L[j] if L[j] < min(L[j - piv:j]) and L[j] <= min(L[j + 1:i + 1]) else None
        phv = H[j] if H[j] > max(H[j - piv:j]) and H[j] >= max(H[j + 1:i + 1]) else None
        if plv is not None and max(H[i - piv + 1:i + 1]) - plv >= P["sig_atr"] * a:
            s2B, s2T, s1B, s1T = s1B, s1T, plv, plv + P["zone_atr"] * a
        if phv is not None and phv - min(L[i - piv + 1:i + 1]) >= P["sig_atr"] * a:
            r2B, r2T, r1T, r1B = r1B, r1T, phv, phv - P["zone_atr"] * a
        if s1B is not None and c < s1B - buf: s1B = s1T = None
        if s2B is not None and c < s2B - buf: s2B = s2T = None
        if r1T is not None and c > r1T + buf: r1T = r1B = None
        if r2T is not None and c > r2T + buf: r2T = r2B = None
        msgs = []
        exitNow = False
        # ---- manage open position ----
        if pos != 0:
            slHit = (l <= aSL) if pos == 1 else (h >= aSL)
            reach = min(aN, int(math.floor(((h - aE) if pos == 1 else (aE - l)) / aStep + 1e-9)))
            newHit = hit if slHit else max(hit, reach)
            gained = sum(kk * aStep for kk in range(hit + 1, newHit + 1))
            slP = (aN - hit) * (aSL - aE) * pos if slHit else 0.0
            allDone = not slHit and newHit >= aN
            timeUp = not slHit and not allDone and i - aBar >= P["max_hold"]
            tmP = (aN - newHit) * (c - aE) * pos if timeUp else 0.0
            real += gained + slP + tmP
            if newHit > hit and not (slHit or allDone or timeUp):
                newSL = aE + pos * (newHit - 1) * aStep if trail else aSL
                msgs.append(f"✅ {tag} TP{newHit} hit" + (f" - move SL to {fp(newSL)}" if trail else ""))
                aSL = newSL
            hit = newHit
            if slHit or allDone or timeUp:
                exitNow = True
                usc = real * aLot * contract
                r = real / (aN * aD)
                trades.append(dict(time=t, usc=usc, r=r))
                kind = "ALL TP HIT" if allDone else ("STOPPED" if slHit and hit == 0 else f"Trailed SL after TP{hit}" if slHit else "CLOSE NOW - time limit")
                msgs.append(f"{'🏁' if usc > 0 else '❌'} {tag} {kind} {usc:+.0f} USC ({r:+.1f}R)")
                pos = 0; hit = 0; real = 0.0
        # ---- signals ----
        mh = P["level_half_atr"] * a
        cR = max(h - l, 1e-9)
        bS = [b for zt, b in ((s1T, s1B), (s2T, s2B)) if zt is not None and l <= zt and c > zt]
        tR = [tp for zb, tp in ((r1B, r1T), (r2B, r2T)) if zb is not None and h >= zb and c < zb]
        wS = any(l <= Lv + mh and c > Lv + mh for Lv in levels)
        wR = any(h >= Lv - mh and c < Lv - mh for Lv in levels)
        buy = (bS or wS) and c > o and min(o, c) - l >= P["wick_min"] * cR and (not P["trend"] or trendUp)
        sell = (tR or wR) and c < o and h - max(o, c) >= P["wick_min"] * cR and (not P["trend"] or trendDn) and not buy
        if pos == 0 and not exitNow and sessOk and not inNews and (buy or sell):
            sg = 1 if buy else -1
            if buy:
                zb = min(bS + ([l - mh] if wS else []))
                d0 = c - (min(zb, l) - buf)
            else:
                zt = max(tR + ([h + mh] if wR else []))
                d0 = (max(zt, h) + buf) - c
            d = max(d0, P["min_sl_atr"] * a)
            opp = [z for z in (r1B, r2B) if z is not None and z > c] if buy else [z for z in (s1T, s2T) if z is not None and z < c]
            roomOk = (not P["room"]) or not opp or (abs((min(opp) if buy else max(opp)) - c) >= P["room_r"] * d)
            n = min(nMax, int(math.floor(riskUsc / (0.01 * (d + spr) * contract) + 1e-9)))
            if d0 > 0 and d <= P["max_risk_atr"] * a and roomOk and n >= 1:
                lot = max(0.01, min(P["max_lot"], math.floor(riskUsc / (n * (d + spr) * contract) * 100 + 1e-9) / 100))
                step = maxR / n * d
                pos, aE, aD, aStep, aN, aLot, aBar, hit, real = sg, c, d, step, n, lot, i, 0, 0.0
                aSL = c - sg * d
                tps = " / ".join(fp(c + sg * kk * step) for kk in range(1, n + 1))
                msgs.append(f"{'🟢' if sg == 1 else '🔴'} {tag} {'BUY' if sg == 1 else 'SELL'} NOW {sym} ~{fp(c)}\n"
                            f"Open {n} orders x {lot:.2f} lot\nSL {fp(aSL)} (all)\nTP {tps}"
                            + ("\nTrail: after each TP move SL up one step" if trail else ""))
        if msgs and messages:
            events.append((t, "\n\n".join(msgs)))
    return events, trades


def run_ha(bars, b60, C, sym):
    events, trades = simulate(bars, b60, C, C["ha"], sym)
    days = {}
    for tr_ in trades:
        k = str(tr_["time"].date())
        w, l_, r, n = days.get(k, (0, 0, 0.0, 0))
        days[k] = (w + (tr_["usc"] > 0), l_ + (tr_["usc"] <= 0), round(r + tr_["r"], 2), n + 1)
    return events, days
