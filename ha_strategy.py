"""HA Zones AUTO v5 - Python port of the Pine indicator (same rules, same defaults).
Zones (2 support + 2 resistance pivots) + weekly levels, Heikin Ashi confirmation,
confluence score (zone/HA 40, 1H EMA 25, RSI/Stoch 20, ATR regime 15), 3-TP ladder,
BE at TP1, early close on HA weakening, time exit. Market entries at candle close.
"""
import datetime as dt, math

UTC = dt.timezone.utc
PH = dt.timezone(dt.timedelta(hours=8))


def sma(x, n):
    out = [None] * len(x)
    for i in range(len(x)):
        w = x[max(0, i - n + 1):i + 1]
        if i >= n - 1 and all(v is not None for v in w):
            out[i] = sum(w) / n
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


def rma(x, n):
    out, prev = [None] * len(x), None
    for i in range(len(x)):
        if i == n - 1:
            prev = sum(x[:n]) / n
        elif i >= n:
            prev = (prev * (n - 1) + x[i]) / n
        out[i] = prev
    return out


def rsi(c, n=14):
    up = [0.0] + [max(c[i] - c[i - 1], 0) for i in range(1, len(c))]
    dn = [0.0] + [max(c[i - 1] - c[i], 0) for i in range(1, len(c))]
    u, d = rma(up, n), rma(dn, n)
    return [None if u[i] is None else 100.0 if d[i] == 0 else 100 - 100 / (1 + u[i] / d[i]) for i in range(len(c))]


def run_ha(bars, b60, C, sym):
    P = C["ha"]
    O = [b[1] for b in bars]; H = [b[2] for b in bars]; L = [b[3] for b in bars]; Cl = [b[4] for b in bars]
    T = [b[0] for b in bars]; N = len(bars)
    tf_min = int(P["timeframe"].replace("min", ""))
    # ATR
    tr = [H[0] - L[0]] + [max(H[i] - L[i], abs(H[i] - Cl[i - 1]), abs(L[i] - Cl[i - 1])) for i in range(1, N)]
    atr = rma(tr, 14)
    atrAvg = sma(atr, 100)
    # Heikin Ashi
    hC = [(O[i] + H[i] + L[i] + Cl[i]) / 4 for i in range(N)]
    hO = [0.0] * N
    for i in range(N):
        hO[i] = (O[i] + Cl[i]) / 2 if i == 0 else (hO[i - 1] + hC[i - 1]) / 2
    hH = [max(H[i], hO[i], hC[i]) for i in range(N)]
    hL = [min(L[i], hO[i], hC[i]) for i in range(N)]
    hRng = [max(hH[i] - hL[i], 0.01) for i in range(N)]
    body = [abs(hC[i] - hO[i]) for i in range(N)]
    avgBody = sma(body, 10)
    green = [hC[i] > hO[i] for i in range(N)]
    red = [hC[i] < hO[i] for i in range(N)]
    upW = [hH[i] - max(hO[i], hC[i]) for i in range(N)]
    loW = [min(hO[i], hC[i]) - hL[i] for i in range(N)]
    wt, sx = P["wick_tol"], P["shrink_x"]
    small = [body[i] <= 0.3 * hRng[i] for i in range(N)]
    strongG = [green[i] and loW[i] <= wt * hRng[i] and avgBody[i] is not None and body[i] > avgBody[i] for i in range(N)]
    strongR = [red[i] and upW[i] <= wt * hRng[i] and avgBody[i] is not None and body[i] > avgBody[i] for i in range(N)]
    # RSI / Stoch
    R14 = rsi(Cl)
    raw = [None] * N
    for i in range(13, N):
        lo, hi = min(L[i - 13:i + 1]), max(H[i - 13:i + 1])
        raw[i] = 100 * (Cl[i] - lo) / (hi - lo) if hi > lo else 0.0
    stK = sma(raw, 3); stD = sma(stK, 3)
    # 1H EMA trend
    c60 = [b[4] for b in b60]; e60 = ema(c60, P["ema_len"]); t60 = [b[0] for b in b60]
    import bisect

    def k60(t):
        ep = int(t.timestamp()) // 3600 * 3600
        k = bisect.bisect_left(t60, dt.datetime.fromtimestamp(ep, UTC)) - 1
        return k if k >= 3 else None

    piv, cw = P["pivot"], P["conf_window"]
    levels = [x for x in P["weekly_levels"] if x > 0]
    s0, s1 = dt.time(7), dt.time(16)
    news = [dt.datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=PH) for s in C["news_ph_time"]]
    contract, spr = C["usc_per_dollar_per_lot"], C["spread"]
    riskUsc = C["balance_usc"] * P["risk_pct"] / 100

    s1B = s1T = s2B = s2T = r1B = r1T = r2B = r2T = None
    zSB = zRT = None; zSBar = zRBar = None; usedS = usedR = True
    inS_hist, inR_hist = [False] * N, [False] * N
    pos = 0; aE = aSL = aR = None; aBar = 0; nO = 0; hit = 0; aLot = 0.0; o1 = o2 = o3 = None; aScore = 0
    events, days = [], {}
    day = None; W = Lo = n = 0; Rd = 0.0
    fp = lambda x: f"{x:.2f}"
    tag = "[HA]"

    for i in range(max(piv * 2, 110), N):
        t, o, h, l, c, a = T[i], O[i], H[i], L[i], Cl[i], atr[i]
        if a is None or atrAvg[i] is None or stD[i] is None or R14[i] is None:
            continue
        kk = k60(t)
        if kk is None or e60[kk - 3] is None:
            continue
        buf = P["sl_buffer_atr"] * a
        key = t.date()  # trading day = 3pm PH -> 6am PH next day (UTC date)
        if key != day:
            day, W, Lo, n, Rd = key, 0, 0, 0, 0.0
        # session / news
        tt = t.time()
        inLon = dt.time(7) <= tt < dt.time(16)
        inNY = dt.time(13) <= tt < dt.time(22)
        m = P["sessions"]
        sessOk = m == "All" or (m == "London + NY" and (inLon or inNY)) or (m == "London only" and inLon) or (m == "NY only" and inNY)
        inNews = any(abs((t - nt).total_seconds()) <= C["news_block_min"] * 60 for nt in news)
        # HA states
        twoWick = upW[i] > wt * hRng[i] and loW[i] > wt * hRng[i]
        shrinkG = green[i] and green[i - 1] and loW[i - 1] <= wt * hRng[i - 1] and body[i] < sx * body[i - 1]
        shrinkR = red[i] and red[i - 1] and upW[i - 1] <= wt * hRng[i - 1] and body[i] < sx * body[i - 1]
        flipDn = red[i] and strongG[i - 1] and not small[i]
        flipUp = green[i] and strongR[i - 1] and not small[i]
        weakL = twoWick or shrinkG or flipDn
        weakS = twoWick or shrinkR or flipUp
        flipUpV = green[i] and loW[i] <= wt * hRng[i] and (red[i - 1] or small[i - 1])
        flipDnV = red[i] and upW[i] <= wt * hRng[i] and (green[i - 1] or small[i - 1])
        ag = P["ha_agree"]
        haOkB = not ag or not (strongR[i] or (red[i] and body[i] > body[i - 1]))
        haOkS = not ag or not (strongG[i] or (green[i] and body[i] > body[i - 1]))
        cR = max(h - l, 0.01)
        bullWick = min(o, c) - l >= P["wick_min"] * cR
        bearWick = h - max(o, c) >= P["wick_min"] * cR
        dc = P["dir_candle"]
        candleOkB = not dc or (c > o and c >= l + 0.5 * cR)
        candleOkS = not dc or (c < o and c <= h - 0.5 * cR)
        knifeB = P["use_knife"] and Cl[i - 4] - c >= P["knife_atr"] * a
        knifeS = P["use_knife"] and c - Cl[i - 4] >= P["knife_atr"] * a
        confB = bullWick or flipUpV or strongG[i]
        confS = bearWick or flipDnV or strongR[i]
        # pivots (confirmed now, located piv bars back)
        j = i - piv
        plv = L[j] if L[j] < min(L[j - piv:j]) and L[j] <= min(L[j + 1:i + 1]) else None
        phv = H[j] if H[j] > max(H[j - piv:j]) and H[j] >= max(H[j + 1:i + 1]) else None
        newSup = plv is not None and max(H[i - piv + 1:i + 1]) - plv >= P["sig_atr"] * a
        newRes = phv is not None and phv - min(L[i - piv + 1:i + 1]) >= P["sig_atr"] * a
        if newSup:
            s2B, s2T, s1B, s1T = s1B, s1T, plv, plv + P["zone_atr"] * a
        if newRes:
            r2B, r2T, r1T, r1B = r1B, r1T, phv, phv - P["zone_atr"] * a
        if s1B is not None and c < s1B - buf: s1B = s1T = None
        if s2B is not None and c < s2B - buf: s2B = s2T = None
        if r1T is not None and c > r1T + buf: r1T = r1B = None
        if r2T is not None and c > r2T + buf: r2T = r2B = None
        inS1 = s1T is not None and l <= s1T and c > s1B
        inS2 = s2T is not None and l <= s2T and c > s2B
        inR1 = r1B is not None and h >= r1B and c < r1T
        inR2 = r2B is not None and h >= r2B and c < r2T
        mh = P["level_half_atr"] * a
        mSl = [Lv for Lv in levels if l <= Lv + mh and c > Lv - mh and o > Lv - mh]
        mRl = [Lv for Lv in levels if h >= Lv - mh and c < Lv + mh and o < Lv + mh]
        inS = inS1 or inS2 or bool(mSl)
        inR = inR1 or inR2 or bool(mRl)
        inS_hist[i], inR_hist[i] = inS, inR
        if inS and not inS_hist[i - 1]:
            zSB = min([s1B] * inS1 + [s2B] * inS2 + [Lv - mh for Lv in mSl]); zSBar = i; usedS = False
        if inR and not inR_hist[i - 1]:
            zRT = max([r1T] * inR1 + [r2T] * inR2 + [Lv + mh for Lv in mRl]); zRBar = i; usedR = False
        needConf = P["confirm_mode"] != "Signal on touch"
        winS = zSBar is not None and i - zSBar <= (cw if needConf else 0)
        winR = zRBar is not None and i - zRBar <= (cw if needConf else 0)
        # score
        htC, htE, htE3 = c60[kk], e60[kk], e60[kk - 3]
        volPts = 15 if 0.6 * atrAvg[i] <= a <= 2.0 * atrAvg[i] else 0
        nearS = any(inS_hist[max(0, i - cw):i + 1])
        nearR = any(inR_hist[max(0, i - cw):i + 1])
        p1B = (20 if nearS else 0) + (10 if green[i] and not small[i] and c > o else 0) + (10 if confB else 0)
        p1S = (20 if nearR else 0) + (10 if red[i] and not small[i] and c < o else 0) + (10 if confS else 0)
        p2B = 25 if htE3 is not None and htC > htE > htE3 else 12 if htC > htE else 0
        p2S = 25 if htE3 is not None and htC < htE < htE3 else 12 if htC < htE else 0
        p3B = (10 if R14[i] > 50 else 5 if R14[i] > 45 else 0) + (10 if stK[i] > stD[i] and stK[i] < 80 else 0)
        p3S = (10 if R14[i] < 50 else 5 if R14[i] < 55 else 0) + (10 if stK[i] < stD[i] and stK[i] > 20 else 0)
        bull, bear = p1B + p2B + p3B + volPts, p1S + p2S + p3S + volPts
        us = P["use_score"]
        scoreOkB = not us or (bull >= P["min_score"] and bear < P["opp_max"])
        scoreOkS = not us or (bear >= P["min_score"] and bull < P["opp_max"])
        rawBuy = not usedS and winS and zSB is not None and c > zSB and haOkB and candleOkB and not knifeB and (not needConf or confB) and scoreOkB
        rawSell = not usedR and winR and zRT is not None and c < zRT and haOkS and candleOkS and not knifeS and (not needConf or confS) and scoreOkS
        structB = min(min(L[i - cw:i + 1]), zSB if zSB is not None else l) - buf
        structS = max(max(H[i - cw:i + 1]), zRT if zRT is not None else h) + buf
        dB0, dS0 = c - structB, structS - c
        dB, dS = max(dB0, P["min_sl_atr"] * a), max(dS0, P["min_sl_atr"] * a)
        okB = dB0 > 0 and dB <= P["max_risk_atr"] * a
        okS = dS0 > 0 and dS <= P["max_risk_atr"] * a

        # ---- manage open trade ----
        msgs = []
        if pos != 0:
            aRs = max(aR, 0.01)
            slHit = (l <= aSL) if pos == 1 else (h >= aSL)
            rc = [(h >= x) if pos == 1 else (l <= x) for x in (o1, o2, o3)]
            reachN = int(rc[0]) + int(nO >= 2 and rc[1]) + int(nO >= 3 and rc[2])
            hitsNew = hit if slHit else max(hit, reachN)
            allTP = not slHit and hitsNew >= nO
            beMove = not slHit and hit == 0 and hitsNew >= 1 and not allTP
            nowR = (c - aE) * pos / aRs
            weak = weakL if pos == 1 else weakS
            early = P["early_close"] and not slHit and not allTP and nowR >= P["close_min_r"] and weak
            expired = not slHit and not allTP and not early and i - aBar >= P["max_hold"]
            exitNow = slHit or allTP or early or expired
            exitR = (aSL - aE) * pos / aRs if slHit else nowR
            q = [((x - aE) * pos / aRs if hitsNew >= k + 1 else exitR) for k, x in enumerate((o1, o2, o3))]
            totR = sum(q[:nO]) / nO
            if beMove and P["send_be"]:
                msgs.append(f"🟠 {tag} TP1 hit - move SL to entry {fp(aE)}")
            aSL = aE if beMove else aSL
            hit = hitsNew
            if exitNow:
                if slHit and hit >= 1: txt = f"➖ {tag} Stopped at entry | total {totR:+.1f}R"
                elif slHit: txt = f"❌ {tag} SL HIT -1R"
                elif allTP: txt = f"🏁 {tag} ALL TP HIT {totR:+.1f}R"
                elif early: txt = f"🟡 {tag} CLOSE NOW - HA weakening ({totR:+.1f}R)"
                else: txt = f"⏱ {tag} CLOSE NOW - time limit ({totR:+.1f}R)"
                W += totR > 0; Lo += totR <= 0; Rd += totR
                msgs.append(txt + f"\nToday {Rd:+.1f}R | {n} trades")
                pos, hit = 0, 0
        else:
            exitNow = False

        # ---- new signal ----
        buySig = rawBuy and okB and pos == 0 and not exitNow and sessOk and not inNews
        sellSig = rawSell and okS and pos == 0 and not exitNow and sessOk and not inNews and not buySig
        if buySig: usedS = True
        if sellSig: usedR = True
        if buySig or sellSig:
            d = dB if buySig else dS
            sgn = 1 if buySig else -1
            tot = riskUsc / ((d + spr) * contract)
            nn = min(P["max_orders"], int(math.floor(tot / 0.01 + 1e-9)))
            if nn >= 1:
                per = min(P["max_lot"], math.floor(tot / nn * 100 + 1e-9) / 100)
                m_ = P["tp_mode"]
                step = P["tp_r"] * d if m_ == "R multiples" else P["tp_points"] if m_ == "Fixed points" else P["tp_atr"] * a
                o1 = c + sgn * (2 * step if nn == 1 else step); o2 = c + sgn * 2 * step; o3 = c + sgn * 3 * step
                pos, aE, aSL, aR, aBar, nO, aLot, hit = sgn, c, c - sgn * d, d, i, nn, per, 0
                aScore = bull if buySig else bear
                n += 1
                tps = " / ".join(fp(x) for x in (o1, o2, o3)[:nn])
                msgs.append(f"{'🟢' if sgn == 1 else '🔴'} {tag} {'BUY' if sgn == 1 else 'SELL'} NOW {sym} (market) ~{fp(c)}\n"
                            f"SL {fp(aSL)} | TP {tps}\nLot {per:.2f} x{nn} | Score {aScore}% | Close after {P['max_hold']} candles")
            else:
                msgs.append(f"⚪ {tag} {'BUY' if buySig else 'SELL'} skipped: SL too far for {P['risk_pct']}% risk")
        days[key] = (W, Lo, round(Rd, 2), n)
        if tt == (dt.datetime.combine(t.date(), dt.time(22)) - dt.timedelta(minutes=tf_min)).time():
            msgs.append(f"📊 {tag} Day closed {key.strftime('%b %d')}: {W}W {Lo}L {Rd:+.1f}R ({n} trades)")
        if msgs:
            events.append((t, "\n\n".join(msgs)))
    return events, days
