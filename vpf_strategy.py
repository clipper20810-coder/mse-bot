"""VPF v1 - Volume Profile + Fib pullback - Python port of the 'VPF v1' Pine indicator (15m XAUUSD).
2+ breaks of structure in a row -> fib from the start of the move to the newest high/low -> zone = fib 50-61.8%
with the volume POC (anchored VWAP from the move's start) near it -> limit at the zone edge, SL below the zone,
target = the high/low. *Twelve Data has no gold volume, so the POC is the plain average price of the move.
"""
import datetime as dt, math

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


def loss_blocked(t, own, ext, stop):
    """True when `stop` losses (AZC + VPF together) already closed earlier today (Manila day)."""
    if not stop:
        return False
    d = t.astimezone(PH).date()
    return sum(1 for x in list(own) + list(ext or []) if x < t and x.astimezone(PH).date() == d) >= stop


def simulate(bars, C, P, sym="XAUUSDc", messages=True, ext_losses=None):
    lossStop = P.get("loss_stop", 0); ownLoss = []
    T = [b[0] for b in bars]; O = [b[1] for b in bars]; H = [b[2] for b in bars]
    L = [b[3] for b in bars]; Cl = [b[4] for b in bars]; N = len(bars)
    tr = [H[0] - L[0]] + [max(H[i] - L[i], abs(H[i] - Cl[i - 1]), abs(L[i] - Cl[i - 1])) for i in range(1, N)]
    atr = rma(tr, 14)
    hlc3 = [(H[i] + L[i] + Cl[i]) / 3 for i in range(N)]
    cum = [0.0] * (N + 1)
    for i in range(N):
        cum[i + 1] = cum[i] + hlc3[i]
    piv, minBos = P["swing"], P["min_bos"]
    contract, spr = C["usc_per_dollar_per_lot"], C["spread"]
    riskUsc = C["balance_usc"] * P["risk_pct"] / 100
    tag = "[VPF]"; fp = lambda x: f"{x:.2f}"
    lastPH = lastPL = None; lastPHb = lastPLb = 0; phUsed = plUsed = False
    bosDir = 0; bosCnt = 0; legStart = None; legStartB = 0; legEnd = None; legTraded = False
    zonePrev = False; ann = None
    pos = 0; aE = aSL = aD = aStep = None; aN = 0; aLot = 0.0; aBar = 0; hit = 0; real = 0.0
    events, trades = [], []
    for i in range(N):
        t, o, h, l, c = T[i], O[i], H[i], L[i], Cl[i]
        a = atr[i]
        # ---- swings + BoS ----
        if i >= 2 * piv:
            j = i - piv
            if H[j] > max(H[j - piv:j]) and H[j] >= max(H[j + 1:i + 1]):
                lastPH, lastPHb, phUsed = H[j], j, False
            if L[j] < min(L[j - piv:j]) and L[j] <= min(L[j + 1:i + 1]):
                lastPL, lastPLb, plUsed = L[j], j, False
        bosUp = lastPH is not None and not phUsed and c > lastPH
        bosDn = lastPL is not None and not plUsed and c < lastPL
        if bosUp: phUsed = True
        if bosDn: plUsed = True
        firstUp = bosUp and bosDir != 1
        firstDn = bosDn and bosDir != -1
        if bosUp: bosCnt = bosCnt + 1 if bosDir == 1 else 1
        elif bosDn: bosCnt = bosCnt + 1 if bosDir == -1 else 1
        if firstUp: legStart, legStartB = lastPL, lastPLb
        elif firstDn: legStart, legStartB = lastPH, lastPHb
        if bosUp: bosDir = 1
        elif bosDn: bosDir = -1
        newLeg = (bosUp or bosDn) and bosCnt >= minBos
        if newLeg: legTraded = False
        legEndPrev = legEnd
        if newLeg:
            legEnd = h if bosDir == 1 else l
        elif bosCnt >= minBos and legEnd is not None:
            legEnd = max(legEnd, h) if bosDir == 1 else min(legEnd, l)
        if a is None:
            zonePrev = False
            continue
        # ---- POC proxy (average price of the move) ----
        k = max(1, min(999, i - legStartB))
        poc = (cum[i + 1] - cum[i + 1 - k]) / k if i + 1 - k >= 0 else hlc3[i]
        # ---- zone ----
        d_ = bosDir
        setupOn = bosCnt >= minBos and legStart is not None and legEndPrev is not None and not legTraded
        rng = abs(legEndPrev - legStart) if setupOn else 0.0
        zoneOk = killNow = False
        if setupOn and rng > 0:
            fz1 = legEndPrev - d_ * P["fib_top"] * rng
            fz2 = legEndPrev - d_ * P["fib_bot"] * rng
            fzK = legEndPrev - d_ * P["fib_kill"] * rng
            zEdge = fz1
            zFar = min(fz2, poc) if d_ == 1 else max(fz2, poc)
            pocNear = abs(poc - (fz1 + fz2) / 2) <= P["poc_tol"] * rng
            zoneOk = (not P["need_poc"]) or pocNear
            killNow = (c < fzK) if d_ == 1 else (c > fzK)
        if killNow: legTraded = True
        tt = t.time()
        inAsia = tt < dt.time(7); inLon = dt.time(7) <= tt < dt.time(16); inNY = dt.time(13) <= tt < dt.time(22)
        m = P["sessions"]
        sessOk = (m == "All" or (m == "London + NY" and (inLon or inNY)) or (m == "London only" and inLon)
                  or (m == "NY only" and inNY) or (m == "Asia only" and inAsia))
        nx = P.get("no_entry_utc")  # v2: no new entries in these UTC hours (late NY fade, tested on 14 months)
        late = bool(nx) and (nx[0] <= t.hour < nx[1])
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
            hit = newHit
            if slHit or allDone or timeUp:
                exitNow = True
                net = real - aN * spr
                usc = net * aLot * contract; r = net / (aN * aD)
                trades.append(dict(time=t, usc=usc, r=r))
                if usc <= 0: ownLoss.append(t)
                kind = "TARGET HIT" if allDone else "STOPPED" if slHit else "CLOSE NOW - time limit"
                msgs.append(f"{'🏁' if net > 0 else '❌'} {tag} {kind} {usc:+.0f} USC ({r:+.1f}R)")
                pos = 0; hit = 0; real = 0.0
        # ---- entry (touch of the zone edge) ----
        blk = loss_blocked(t, ownLoss, ext_losses, lossStop) or late
        if zoneOk and not killNow and pos == 0 and not exitNow and sessOk and not blk and ((l <= zEdge) if d_ == 1 else (h >= zEdge)):
            gE = min(o, zEdge) if d_ == 1 else max(o, zEdge)
            gSL = zFar - d_ * (P["sl_buf_atr"] * a + spr)
            gD = abs(gE - gSL); gTP = legEndPrev
            gRR = (gTP - gE) * d_ / gD if gD > 0 else 0.0
            gN = min(P["max_orders"], int(math.floor(riskUsc / (0.01 * (gD + spr) * contract) + 1e-9))) if gD > 0 else 0
            if gD > 0 and gD <= P["max_sl_atr"] * a and gRR >= P["min_rr"] and gN >= 1 and (gE > gSL if d_ == 1 else gE < gSL):
                lot = max(0.01, min(P["max_lot"], math.floor(riskUsc / (gN * (gD + spr) * contract) * 100 + 1e-9) / 100))
                legTraded = True
                side = "BUY" if d_ == 1 else "SELL"
                msgs.append(f"{'🟢' if d_ == 1 else '🔴'} {tag} {side} {sym} ~{fp(gE)} - zone touched (enter now if your limit did not fill)\n"
                            f"{gN} x {lot:.2f} lot (risk ~{gN * lot * (gD + spr) * contract:.0f} USC)\nSL {fp(gSL)}\nTP {fp(gTP)} ({gRR:.1f}R)")
                ann = None
                if (l <= gSL) if d_ == 1 else (h >= gSL):
                    usc = -(gD + spr) * lot * contract * gN; r = -(gD + spr) / gD
                    trades.append(dict(time=t, usc=usc, r=r))
                    ownLoss.append(t)
                    msgs.append(f"❌ {tag} STOPPED same candle {usc:+.0f} USC ({r:+.1f}R)")
                else:
                    pos, aE, aSL, aD, aN, aLot, aBar, hit, real = d_, gE, gSL, gD, gN, lot, i, 0, 0.0
                    aStep = (gTP - gE) * d_ / gN
                zoneOk = False
        # ---- limit heads-up / move / cancel ----
        near = zoneOk and abs(c - zEdge) <= P["alert_atr"] * a
        if zoneOk and pos == 0 and not killNow and not blk and (near or ann is not None):
            slp = zFar - d_ * (P["sl_buf_atr"] * a + spr)
            side = "BUY" if d_ == 1 else "SELL"
            if ann is None:
                msgs.append(f"👀 {tag} {sym} {'bull' if d_ == 1 else 'bear'} leg - place {side} LIMIT {fp(zEdge)}\n"
                            f"SL {fp(slp)} | TP {fp(legEndPrev)}")
                ann = zEdge
            elif abs(zEdge - ann) > 0.3 * a:
                msgs.append(f"🔁 {tag} Move {side} LIMIT to {fp(zEdge)} | SL {fp(slp)} | TP {fp(legEndPrev)}")
                ann = zEdge
        elif ann is not None and pos == 0:
            msgs.append(f"❎ {tag} Cancel the {sym} limit order (setup gone)")
            ann = None
        zonePrev = zoneOk
        if msgs and messages:
            events.append((t, "\n\n".join(msgs)))
    return events, trades


def run_vpf(bars, C, sym, ext_losses=None):
    events, trades = simulate(bars, C, C["vpf"], sym, ext_losses=ext_losses)
    return events, trades
