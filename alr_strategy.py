"""ALR - Akie Liquidity Reversal (built from all the videos' common core).
1) Liquidity pools: Asia range high/low (00:00-07:00 UTC) and previous day high/low.
2) Only in kill zones: London 07:00-10:00 UTC, NY 13:00-16:00 UTC. Max 1 trade per kill zone.
3) Sweep: wick through a pool, candle CLOSES back inside (body close through = run, no trade).
4) Confirmation: 5m body close past the last swing (CHoCH) within 'arm_bars' candles.
5) Entry at the CHoCH candle close. SL past the sweep wick + buffer + spread.
6) Target = the OPPOSITE pool (Asia high swept -> Asia low). Skip if target < min_rr.
7) Leftover trades close at the end of the kill zone + 'extra_bars'.
"""
import datetime as dt, math


def rma(x, n):
    out, prev = [None] * len(x), None
    for i in range(len(x)):
        if i == n - 1:
            prev = sum(x[:n]) / n
        elif i >= n:
            prev = (prev * (n - 1) + x[i]) / n
        out[i] = prev
    return out


def piv_vals(x, n, high):
    out, last = [None] * len(x), None
    for i in range(len(x)):
        j = i - n
        if j - n >= 0:
            v = x[j]
            if (high and v > max(x[j - n:j]) and v >= max(x[j + 1:i + 1])) or (not high and v < min(x[j - n:j]) and v <= min(x[j + 1:i + 1])):
                last = v
        out[i] = last
    return out


DEFAULT = dict(pools="Asia + prev day", kz="London + NY", nE=2, arm_bars=12, min_rr=2.0, max_sl_atr=3.0,
               sl_buf_atr=0.1, extra_bars=24, risk_pct=1.0, tp_mode="Opposite pool", fixed_r=2.0)


def simulate(b5, C, P=None, sym="XAUUSDc", messages=True):
    P = dict(DEFAULT, **(P or {}))
    T = [b[0] for b in b5]; O = [b[1] for b in b5]; H = [b[2] for b in b5]; L = [b[3] for b in b5]; Cl = [b[4] for b in b5]
    N = len(b5)
    tr = [H[0] - L[0]] + [max(H[i] - L[i], abs(H[i] - Cl[i - 1]), abs(L[i] - Cl[i - 1])) for i in range(1, N)]
    atr = rma(tr, 14)
    ePH, ePL = piv_vals(H, P["nE"], True), piv_vals(L, P["nE"], False)
    spr, contract = C["spread"], C["usc_per_dollar_per_lot"]
    riskUsc = C["balance_usc"] * P["risk_pct"] / 100
    fp = lambda x: f"{x:.2f}"
    day = None; aH = aL = None; aRunH = aRunL = None; pdH = pdL = None; dRunH = dRunL = None
    used = set(); arm = None; pos = None
    events, trades = [], []
    for i in range(1, N):
        t, o, h, l, c, a = T[i], O[i], H[i], L[i], Cl[i], atr[i]
        d = t.date(); tt = t.time()
        if d != day:
            if dRunH is not None:
                pdH, pdL = dRunH, dRunL
            day, dRunH, dRunL = d, h, l
            aRunH = aRunL = aH = aL = None
            used = set(); arm = None
        else:
            dRunH, dRunL = max(dRunH, h), min(dRunL, l)
        if tt < dt.time(7):
            aRunH = h if aRunH is None else max(aRunH, h)
            aRunL = l if aRunL is None else min(aRunL, l)
        elif aH is None and aRunH is not None:
            aH, aL = aRunH, aRunL
        inL = dt.time(7) <= tt < dt.time(10)
        inN = dt.time(13) <= tt < dt.time(16)
        kzOk = (inL and P["kz"] in ("London + NY", "London only")) or (inN and P["kz"] in ("London + NY", "NY only"))
        kzName = "L" if inL else "N" if inN else None
        msgs = []
        if a is None:
            continue
        buf = P["sl_buf_atr"] * a + spr
        # ---- manage position ----
        if pos:
            sg = pos["dir"]
            slHit = (l <= pos["sl"]) if sg == 1 else (h >= pos["sl"])
            tpHit = not slHit and ((h >= pos["tp"]) if sg == 1 else (l <= pos["tp"]))
            tUp = not slHit and not tpHit and i - pos["bar"] >= pos["maxbars"]
            if slHit or tpHit or tUp:
                px = pos["sl"] if slHit else pos["tp"] if tpHit else c
                r = (px - pos["en"]) * sg / pos["risk"]
                usc = (px - pos["en"]) * sg * pos["lot"] * contract
                trades.append(dict(time=t, r=r, usc=usc))
                msgs.append(f"{'🏁' if r > 0 else '❌'} [ALR] {'TP HIT' if tpHit else 'SL HIT' if slHit else 'CLOSE NOW (time)'} {r:+.1f}R ({usc:+.0f} USC)")
                pos = None
        # ---- pools ----
        pools = []
        if P["pools"] in ("Asia + prev day", "Asia only") and aH is not None and tt >= dt.time(7):
            pools += [("Asia high", aH, aL), ("Asia low", aL, aH)]
        if P["pools"] in ("Asia + prev day", "Prev day only") and pdH is not None:
            pools += [("prev day high", pdH, pdL), ("prev day low", pdL, pdH)]
        # ---- armed: wait CHoCH ----
        if arm and not pos:
            sg = arm["dir"]
            arm["ext"] = max(arm["ext"], h) if sg == -1 else min(arm["ext"], l)
            run = (c > arm["lvl"]) if sg == -1 else (c < arm["lvl"])
            if run or i - arm["bar"] > P["arm_bars"] or not kzOk:
                arm = None
            elif (sg == -1 and c < arm["ch"]) or (sg == 1 and c > arm["ch"]):
                en = c
                sl = arm["ext"] + buf if sg == -1 else arm["ext"] - buf
                risk = abs(en - sl)
                tp = arm["tgt"] if P["tp_mode"] == "Opposite pool" else en + sg * P["fixed_r"] * risk
                rr = (tp - en) * sg / risk if risk > 0 else 0
                lot = math.floor(riskUsc / ((risk + spr) * contract) * 100 + 1e-9) / 100 if risk > 0 else 0
                if P.get("ignore_lot"):
                    lot = max(lot, 0.01)
                if risk > 0 and risk <= P["max_sl_atr"] * a and rr >= P["min_rr"] and lot >= 0.01:
                    left = (dt.datetime.combine(d, dt.time(10 if arm["kz"] == "L" else 16), tzinfo=t.tzinfo) - t).total_seconds() / 300
                    pos = dict(dir=sg, en=en, sl=sl, tp=tp, risk=risk, lot=lot, bar=i, maxbars=int(left) + P["extra_bars"])
                    used.add(arm["kz"])
                    msgs.append(f"{'🟢' if sg == 1 else '🔴'} [ALR] {'BUY' if sg == 1 else 'SELL'} NOW {sym} ~{fp(en)}\n"
                                f"Swept {arm['name']} + 5m CHoCH\nSL {fp(sl)} | TP {fp(tp)} ({rr:.1f}R)\nLot {lot:.2f}")
                arm = None
        # ---- new sweep ----
        if not arm and not pos and kzOk and kzName not in used:
            for name, lvl, opp in pools:
                if "high" in name and h > lvl and c < lvl and Cl[i - 1] <= lvl and ePL[i - 1] is not None:
                    arm = dict(dir=-1, lvl=lvl, tgt=opp, ext=h, ch=ePL[i - 1], bar=i, kz=kzName, name=name)
                    break
                if "low" in name and l < lvl and c > lvl and Cl[i - 1] >= lvl and ePH[i - 1] is not None:
                    arm = dict(dir=1, lvl=lvl, tgt=opp, ext=l, ch=ePH[i - 1], bar=i, kz=kzName, name=name)
                    break
            if arm and messages:
                msgs.append(f"👀 [ALR] {sym} swept {arm['name']} {fp(arm['lvl'])} - wait 5m CHoCH past {fp(arm['ch'])}")
        if msgs and messages:
            events.append((t, "\n\n".join(msgs)))
    return events, trades
