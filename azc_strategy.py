"""AZC v1 - Akie Zone Confluence - Python port of the 'AZC v1' Pine indicator (15m XAUUSD).
LOCATION (need >= 1): order block, supply/demand, support/resistance, previous day high/low sweep
(wick into the zone, close back out). CONFIRMATION (+1 each): rejection wick, engulfing, stochastic
extreme, 1H structure, premium/discount, volume*, room to the next opposite zone.
Trade when score >= min_score. SL past the zone (min 1 ATR, skip if > 4 ATR). Orders sized to risk %,
TPs spread evenly to max_r (1 order = single TP at max_r). Leftovers close after max_hold candles.
*Twelve Data has no gold volume, so 'Vol' uses candle range > X times its 20-candle average instead.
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


def loss_blocked(t, own, ext, stop):
    """True when `stop` losses (AZC + VPF together) already closed earlier today (Manila day)."""
    if not stop:
        return False
    d = t.astimezone(PH).date()
    return sum(1 for x in list(own) + list(ext or []) if x < t and x.astimezone(PH).date() == d) >= stop


def simulate(bars, b60, C, P, sym="XAUUSDc", messages=True, ext_losses=None):
    lossStop = P.get("loss_stop", 0); ownLoss = []
    """Returns (events, trades). trades = list of dicts with time, usc, r, grade."""
    T = [b[0] for b in bars]; O = [b[1] for b in bars]; H = [b[2] for b in bars]
    L = [b[3] for b in bars]; Cl = [b[4] for b in bars]; N = len(bars)
    tr = [H[0] - L[0]] + [max(H[i] - L[i], abs(H[i] - Cl[i - 1]), abs(L[i] - Cl[i - 1])) for i in range(1, N)]
    atr = rma(tr, 14)
    rngs = [H[i] - L[i] for i in range(N)]
    # stochastic %K(14) smoothed 3
    raw = [None] * N
    for i in range(13, N):
        hh, ll = max(H[i - 13:i + 1]), min(L[i - 13:i + 1])
        raw[i] = 100 * (Cl[i] - ll) / (hh - ll) if hh > ll else 50.0
    K = [None] * N
    for i in range(15, N):
        K[i] = sum(raw[i - 2:i + 1]) / 3
    t60 = [b[0] for b in b60]; c60 = [b[4] for b in b60]; e60 = ema(c60, 50)
    piv = P["pivot"]; tag = P.get("tag", "[AZC]"); fp = lambda x: f"{x:.2f}"
    contract, spr = C["usc_per_dollar_per_lot"], C["spread"]
    riskUsc = C["balance_usc"] * P["risk_pct"] / 100
    nOrd, maxR, trail = P["max_orders"], P["max_r"], P["trail"]
    dispK, baseK = P["disp_atr"], P["base_atr"]
    sT = sB = rT = rB = oT = oB = qT = qB = dT = dB = uT = uB = None
    dRH = dRL = pdH = pdL = None; dKey = None
    pos = 0; aE = aSL = aD = aStep = None; aN = 0; aLot = 0.0; aBar = 0; hit = 0; real = 0.0; aG = 1
    events, trades = [], []
    start = max(piv * 2 + 1, 20)
    useCh = P.get("entry") == "choch"; chPiv = P.get("ch_piv", 2); armBars = P.get("arm_bars", 6)
    minSlSp = P.get("min_sl_spread", 0); maxDay = P.get("max_day", 999)
    armD = 0; armExt = armCh = None; armBar = 0; armSc = 0; armWhy = ""; dayN = 0; lastPH2 = lastPL2 = None
    for i in range(N):
        t, o, h, l, c = T[i], O[i], H[i], L[i], Cl[i]
        # previous day (Manila day) - tracked from the first bar
        key = t.astimezone(PH).date()
        if key != dKey:
            if dRH is not None:
                pdH, pdL = dRH, dRL
            dRH, dRL, dKey = h, l, key
            dayN = 0
        else:
            dRH, dRL = max(dRH, h), min(dRL, l)
        a = atr[i]
        if i < start or a is None or K[i] is None:
            continue
        dMid = (dRH + dRL) / 2
        buf = 0.2 * a
        body = abs(c - o)
        cR = max(h - l, 1e-9)
        tt = t.time()
        inAsia = tt < dt.time(7)
        inLon = dt.time(7) <= tt < dt.time(16)
        inNY = dt.time(13) <= tt < dt.time(22)
        m = P["sessions"]
        sessOk = (m == "All" or (m == "London + NY" and (inLon or inNY)) or (m == "London only" and inLon)
                  or (m == "NY only" and inNY) or (m == "Asia only" and inAsia))
        # 1H structure from last CLOSED 1H candles
        k = bisect.bisect_left(t60, t.replace(minute=0, second=0, microsecond=0)) - 1
        upT = dnT = False
        if k >= 2 and e60[k] is not None and e60[k - 2] is not None:
            upT = c60[k] > e60[k] and e60[k] > e60[k - 2]
            dnT = c60[k] < e60[k] and e60[k] < e60[k - 2]
        # ---- support / resistance ----
        j = i - piv
        plv = L[j] if L[j] < min(L[j - piv:j]) and L[j] <= min(L[j + 1:i + 1]) else None
        phv = H[j] if H[j] > max(H[j - piv:j]) and H[j] >= max(H[j + 1:i + 1]) else None
        if plv is not None and max(H[i - piv + 1:i + 1]) - plv >= P["sig_atr"] * a:
            sB, sT = plv, plv + P["zone_atr"] * a
        if phv is not None and phv - min(L[i - piv + 1:i + 1]) >= P["sig_atr"] * a:
            rT, rB = phv, phv - P["zone_atr"] * a
        # ---- order blocks ----
        if c > o and body >= dispK * a and c > max(H[i - 10:i]):
            iB = next((n for n in (1, 2, 3) if Cl[i - n] < O[i - n]), 0)
            if iB:
                oT, oB = H[i - iB], L[i - iB]
        if c < o and body >= dispK * a and c < min(L[i - 10:i]):
            iS = next((n for n in (1, 2, 3) if Cl[i - n] > O[i - n]), 0)
            if iS:
                qT, qB = H[i - iS], L[i - iS]
        # ---- supply / demand ----
        small = abs(Cl[i - 1] - O[i - 1]) <= baseK * a
        if c > o and body >= dispK * a and small:
            dT, dB = max(O[i - 1], Cl[i - 1]), L[i - 1]
        if c < o and body >= dispK * a and small:
            uT, uB = H[i - 1], min(O[i - 1], Cl[i - 1])
        # ---- broken zones removed ----
        if sB is not None and c < sB - buf: sT = sB = None
        if rT is not None and c > rT + buf: rT = rB = None
        if oB is not None and c < oB - buf: oT = oB = None
        if qT is not None and c > qT + buf: qT = qB = None
        if dB is not None and c < dB - buf: dT = dB = None
        if uT is not None and c > uT + buf: uT = uB = None
        msgs = []; exitNow = False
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
            hitBefore = hit
            hit = newHit
            if slHit or allDone or timeUp:
                exitNow = True
                net = real - aN * spr
                usc = net * aLot * contract
                r = net / (aN * aD)
                trades.append(dict(time=t, usc=usc, r=r, grade=aG))
                if usc <= 0: ownLoss.append(t)
                kind = ("ALL TP HIT" if allDone else "STOPPED" if slHit and hitBefore == 0
                        else f"Trailed SL after TP{hitBefore}" if slHit else "CLOSE NOW - time limit")
                msgs.append(f"{'🏁' if net > 0 else '❌'} {tag} {kind} {usc:+.0f} USC ({r:+.1f}R)")
                pos = 0; hit = 0; real = 0.0
        # ---- LOCATION taps ----
        tS = P["sr"] and sT is not None and l <= sT and c > sT
        tO = P["ob"] and oT is not None and l <= oT and c > oT
        tD = P["sd"] and dT is not None and l <= dT and c > dT
        tP = P["pd"] and pdL is not None and l < pdL and c > pdL
        tR = P["sr"] and rB is not None and h >= rB and c < rB
        tQ = P["ob"] and qB is not None and h >= qB and c < qB
        tU = P["sd"] and uB is not None and h >= uB and c < uB
        tH = P["pd"] and pdH is not None and h > pdH and c < pdH
        locB = tS + tO + tD + tP
        locS = tR + tQ + tU + tH
        zBot = min([z for z, f in ((sB, tS), (oB, tO), (dB, tD)) if f] + [l])
        zTop = max([z for z, f in ((rT, tR), (qT, tQ), (uT, tU)) if f] + [h])
        slL = max(c - (zBot - buf), P["min_sl_atr"] * a)
        slS = max((zTop + buf) - c, P["min_sl_atr"] * a)
        # ---- CONFIRMATION ----
        wkB = min(o, c) - l >= P["wick_min"] * cR
        wkS = h - max(o, c) >= P["wick_min"] * cR
        enB = c > o and Cl[i - 1] < O[i - 1] and c >= O[i - 1]
        enS = c < o and Cl[i - 1] > O[i - 1] and c <= O[i - 1]
        stB = min(K[i - 2:i + 1]) <= P["k_lo"] if K[i - 2] is not None else False
        stS = max(K[i - 2:i + 1]) >= P["k_hi"] if K[i - 2] is not None else False
        vOk = rngs[i] > P["vol_mult"] * (sum(rngs[i - 20:i]) / 20)
        pdBz, pdSz = c < dMid, c > dMid
        above = [z for z in (rB, qB, uB, pdH) if z is not None and z > c]
        below = [z for z in (sT, oT, dT, pdL) if z is not None and z < c]
        rmB = not above or min(above) - c >= P["room_r"] * slL
        rmS = not below or c - max(below) >= P["room_r"] * slS
        scB = locB + wkB + enB + stB + upT + pdBz + vOk + rmB
        scS = locS + wkS + enS + stS + dnT + pdSz + vOk + rmS
        nL = min(nOrd, int(math.floor(riskUsc / (0.01 * (slL + spr) * contract) + 1e-9)))
        nS = min(nOrd, int(math.floor(riskUsc / (0.01 * (slS + spr) * contract) + 1e-9)))
        # minor swings for the CHoCH stage
        if i >= 2 * chPiv:
            jj = i - chPiv
            if H[jj] > max(H[jj - chPiv:jj]) and H[jj] >= max(H[jj + 1:i + 1]): lastPH2 = H[jj]
            if L[jj] < min(L[jj - chPiv:jj]) and L[jj] <= min(L[jj + 1:i + 1]): lastPL2 = L[jj]
        whyB = " ".join(w for w, f in (("OB", tO), ("Demand", tD), ("Support", tS), ("PDL-sweep", tP)) if f) + " | " + " ".join(w for w, f in (("Wick", wkB), ("Engulf", enB), ("Stoch", stB), ("1H-up", upT), ("Discount", pdBz), ("Vol", vOk), ("Room", rmB)) if f)
        whyS = " ".join(w for w, f in (("OB", tQ), ("Supply", tU), ("Resistance", tR), ("PDH-sweep", tH)) if f) + " | " + " ".join(w for w, f in (("Wick", wkS), ("Engulf", enS), ("Stoch", stS), ("1H-down", dnT), ("Premium", pdSz), ("Vol", vOk), ("Room", rmS)) if f)
        base = pos == 0 and not exitNow and sessOk and dayN < maxDay and not loss_blocked(t, ownLoss, ext_losses, lossStop)
        armB0 = base and armD == 0 and locB >= 1 and scB >= P["min_score"] and (not P["trend_only"] or upT)
        armS0 = base and armD == 0 and locS >= 1 and scS >= P["min_score"] and (not P["trend_only"] or dnT)
        buy = sell = False; d = n = sc = 0; why = ""
        if useCh:
            if armD == 1: armExt = min(armExt, l)
            elif armD == -1: armExt = max(armExt, h)
            chB = armD == 1 and c > armCh and c > o
            chS = armD == -1 and c < armCh and c < o
            dCh = 0.0
            if armD == 1: dCh = max(c - (armExt - buf), P["min_sl_atr"] * a, minSlSp * spr)
            elif armD == -1: dCh = max((armExt + buf) - c, P["min_sl_atr"] * a, minSlSp * spr)
            nCh = min(nOrd, int(math.floor(riskUsc / (0.01 * (dCh + spr) * contract) + 1e-9))) if dCh > 0 else 0
            okCh = (chB or chS) and base and dCh <= P["max_sl_atr"] * a and nCh >= 1
            armKill = armD != 0 and not okCh and (i - armBar >= armBars or chB or chS or not sessOk or pos != 0)
            if okCh:
                buy, sell = armD == 1, armD == -1
                d, n, sc, why = dCh, nCh, armSc, armWhy
            armDir0 = (1 if armB0 and (not armS0 or scB >= scS) else -1 if armS0 else 0) if armD == 0 else 0
            if armDir0:
                armExt = l if armDir0 == 1 else h
                if armDir0 == 1: armCh = lastPH2 if lastPH2 is not None and lastPH2 > c else max(H[i - 2:i + 1])
                else: armCh = lastPL2 if lastPL2 is not None and lastPL2 < c else min(L[i - 2:i + 1])
                armBar, armSc, armWhy = i, (scB if armDir0 == 1 else scS), (whyB if armDir0 == 1 else whyS)
                if P["one_use"]:
                    if armDir0 == 1:
                        if tS: sT = sB = None
                        if tO: oT = oB = None
                        if tD: dT = dB = None
                    else:
                        if tR: rT = rB = None
                        if tQ: qT = qB = None
                        if tU: uT = uB = None
            armD = 0 if (buy or sell or armKill) else (armDir0 if armDir0 else armD)
        else:
            okB = armB0 and c > o and slL <= P["max_sl_atr"] * a and nL >= 1
            okS = armS0 and c < o and slS <= P["max_sl_atr"] * a and nS >= 1
            buy = okB and (not okS or scB >= scS)
            sell = okS and not buy
            if buy or sell:
                d, n, sc, why = (slL, nL, scB, whyB) if buy else (slS, nS, scS, whyS)
                if P["one_use"]:
                    if buy:
                        if tS: sT = sB = None
                        if tO: oT = oB = None
                        if tD: dT = dB = None
                    else:
                        if tR: rT = rB = None
                        if tQ: qT = qB = None
                        if tU: uT = uB = None
        if buy or sell:
            dayN += 1
            sg = 1 if buy else -1
            g = 3 if sc >= 7 else 2 if sc >= 5 else 1
            lot = max(0.01, min(P["max_lot"], math.floor(riskUsc / (n * (d + spr) * contract) * 100 + 1e-9) / 100))
            step = maxR / n * d
            pos, aE, aD, aStep, aN, aLot, aBar, hit, real, aG = sg, c, d, step, n, lot, i, 0, 0.0, g
            aSL = c - sg * d
            tps = " / ".join(fp(c + sg * kk * step) for kk in range(1, n + 1))
            risk = n * lot * (d + spr) * contract
            msgs.append(f"{'🟢' if sg == 1 else '🔴'} {tag} {'BUY' if sg == 1 else 'SELL'} NOW {sym} ~{fp(c)}\n"
                        f"Grade {'ABC'[3 - g]} ({sc}/11): {why}\n"
                        f"{n} x {lot:.2f} lot (risk ~{risk:.0f} USC)\nSL {fp(aSL)}\nTP {tps}")
        if msgs and messages:
            events.append((t, "\n\n".join(msgs)))
    return events, trades


def run_azc(bars, b60, C, sym, key="azc", ext_losses=None):
    events, trades = simulate(bars, b60, C, C[key], sym, ext_losses=ext_losses)
    days = {}
    for tr_ in trades:
        k = str(tr_["time"].date())
        w, l_, r, n = days.get(k, (0, 0, 0.0, 0))
        days[k] = (w + (tr_["usc"] > 0), l_ + (tr_["usc"] <= 0), round(r + tr_["r"], 2), n + 1)
    return events, days, trades
