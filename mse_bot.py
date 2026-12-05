"""MSE + HA bot v2 (MSE Scalp v1.3 + HA Zones AUTO v5) - Python port of the 'MSE Scalp v1.3' Pine indicator.
Market Shift Entry model: 1H swing + 15m internal bias -> 15m zone + premium/discount
-> 5m liquidity sweep -> 5m body-close market shift -> limit at new 5m zone.
Runs every 5 min (GitHub Actions), replays recent bars, sends new events to Telegram.
"""
import bisect, csv, datetime as dt, json, math, os, re, sys
import requests
from ha_strategy import run_ha
from azc_strategy import run_azc
from vpf_strategy import run_vpf
from council_strategy import run_council, simulate as council_sim
import news

UTC = dt.timezone.utc
PH = dt.timezone(dt.timedelta(hours=8))
ROOT = os.path.dirname(os.path.abspath(__file__))
C = json.load(open(os.path.join(ROOT, "config.json")))
STATE = os.path.join(ROOT, "state.json")
JOURNAL = os.path.join(ROOT, "council_journal.csv")   # every Council signal + result, saved by the workflow
TD_KEY = os.environ.get("TD_API_KEY", "")
TG_TOKEN = os.environ.get("TG_TOKEN", "")
TG_CHAT = os.environ.get("TG_CHAT_ID", "")
TG_CHAT_AZS = os.environ.get("TG_CHAT_ID_AZS", "")  # optional 2nd channel for AZS watch signals


# ---------------- data ----------------
def fetch(interval, minutes, size, symbol=None):
    r = requests.get("https://api.twelvedata.com/time_series", timeout=30, params=dict(
        symbol=symbol or C["data_symbol"], interval=interval, outputsize=size, timezone="UTC", apikey=TD_KEY)).json()
    if r.get("status") != "ok":
        raise SystemExit(f"Twelve Data error ({interval}): {r.get('message', r)}")
    now = dt.datetime.now(UTC)
    bars = []
    for v in r["values"]:
        t = dt.datetime.strptime(v["datetime"][:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
        if t + dt.timedelta(minutes=minutes) <= now:  # closed bars only
            bars.append((t, float(v["open"]), float(v["high"]), float(v["low"]), float(v["close"])))
    bars.sort(key=lambda b: b[0])
    return bars


def agg15(b5):
    now = dt.datetime.now(UTC)
    out, cur = [], None
    for t, o, h, l, c in b5:
        k = t.replace(minute=t.minute - t.minute % 15, second=0, microsecond=0)
        if cur and cur[0] == k:
            cur = [k, cur[1], max(cur[2], h), min(cur[3], l), c]
        else:
            if cur: out.append(tuple(cur))
            cur = [k, o, h, l, c]
    if cur and cur[0] + dt.timedelta(minutes=15) <= now:
        out.append(tuple(cur))
    return out


# ---------------- indicators (Pine equivalents) ----------------
def atr(H, L, Cl, p=14):
    n = len(Cl)
    tr = [H[0] - L[0]] + [max(H[i] - L[i], abs(H[i] - Cl[i - 1]), abs(L[i] - Cl[i - 1])) for i in range(1, n)]
    a = [None] * n
    for i in range(n):
        if i == p - 1:
            a[i] = sum(tr[:p]) / p
        elif i >= p:
            a[i] = (a[i - 1] * (p - 1) + tr[i]) / p
    return a


def pivots(x, n, high):
    """ta.valuewhen(not na(ta.pivothigh/low(x, n, n)), x[n], 0)"""
    out, last = [None] * len(x), None
    for i in range(len(x)):
        j = i - n
        if j - n >= 0:
            v, left, right = x[j], x[j - n:j], x[j + 1:i + 1]
            if (high and v > max(left) and v >= max(right)) or (not high and v < min(left) and v <= min(right)):
                last = v
        out[i] = last
    return out


def analyze(bars, n, zones=False):
    O = [b[1] for b in bars]; H = [b[2] for b in bars]; L = [b[3] for b in bars]; Cl = [b[4] for b in bars]
    N = len(bars)
    A = atr(H, L, Cl)
    ph, pl = pivots(H, n, True), pivots(L, n, False)
    d, bu, be = [0] * N, [99999] * N, [99999] * N
    lb = le = None
    for i in range(N):
        if i > 0 and ph[i - 1] is not None and Cl[i] > ph[i - 1]:
            lb = i
        if i > 0 and pl[i - 1] is not None and Cl[i] < pl[i - 1]:
            le = i
        bu[i] = i - lb if lb is not None else 99999
        be[i] = i - le if le is not None else 99999
        d[i] = 1 if bu[i] < be[i] else -1 if be[i] < bu[i] else 0
    res = dict(t=[b[0] for b in bars], O=O, H=H, L=L, C=Cl, atr=A, ph=ph, pl=pl, dir=d)
    if zones:
        look, mom, zmax = C["zone_lookback"], C["zone_impulse_candles"], C["zone_max_atr_15m"]
        dzT, dzB, szT, szB = [None] * N, [None] * N, [None] * N, [None] * N
        cur = [None, None, None, None]
        for i in range(N):
            if i >= max(look - 1, 4) and A[i] is not None:
                bullBos = bu[i] == 0 and (i == 0 or bu[i - 1] != 0)
                bearBos = be[i] == 0 and (i == 0 or be[i - 1] != 0)
                up = sum(1 for k in range(i - 4, i + 1) if Cl[k] > O[k])
                dn = sum(1 for k in range(i - 4, i + 1) if Cl[k] < O[k])
                w = range(i - look + 1, i + 1)
                jd = min(reversed(w), key=lambda k: L[k])
                js = max(reversed(w), key=lambda k: H[k])
                dBot, sTop = L[jd], H[js]
                dTop = max(min(max(O[jd], Cl[jd]), dBot + zmax * A[i]), dBot + 0.1 * A[i])
                sBot = min(max(min(O[js], Cl[js]), sTop - zmax * A[i]), sTop - 0.1 * A[i])
                if bullBos and up >= mom:
                    cur[0], cur[1] = dTop, dBot
                if bearBos and dn >= mom:
                    cur[2], cur[3] = sTop, sBot
            dzT[i], dzB[i], szT[i], szB[i] = cur
        res.update(dzT=dzT, dzB=dzB, szT=szT, szB=szB)
    return res


def htf_index(htf_times, t, minutes):
    """Pine request.security(x[1], lookahead_on): last HTF bar that opened before the HTF bar containing t."""
    ep = int(t.timestamp()) // (minutes * 60) * (minutes * 60)
    start = dt.datetime.fromtimestamp(ep, UTC)
    k = bisect.bisect_left(htf_times, start) - 1
    return k if k >= 0 else None


# ---------------- strategy replay ----------------
def fp(x):
    return f"{x:.2f}"


def run(b5, b15, b60):
    nE = C["n_entry_5m"]
    A5, A15, A60 = analyze(b5, nE), analyze(b15, C["n_internal_15m"], zones=True), analyze(b60, C["n_swing_1h"])
    T5, O, H, L, Cl, atr5, ePH, ePL = A5["t"], A5["O"], A5["H"], A5["L"], A5["C"], A5["atr"], A5["ph"], A5["pl"]
    s0 = dt.datetime.strptime(C["session_utc"][0], "%H:%M").time()
    s1 = dt.datetime.strptime(C["session_utc"][1], "%H:%M").time()
    news = [dt.datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=PH) for s in C["news_ph_time"]]
    risk, bal, sym = C["risk_pct"], C["balance_usc"], C["mt5_symbol"]

    st = dT = 0; zT = zB = swX = None; armB = swB = pB = nP = 0
    en = sl = tp = rrP = lotP = None
    deadD = deadS = None
    day = None; W = Lo = dayN = 0; R = 0.0
    days, events, trades = {}, [], []

    for i in range(1, len(T5)):
        t, o, h, l, c, a = T5[i], O[i], H[i], L[i], Cl[i], atr5[i]
        if a is None:
            continue
        k15, k60 = htf_index(A15["t"], t, 15), htf_index(A60["t"], t, 60)
        if k15 is None or k60 is None:
            continue
        h1Dir, mDir = A60["dir"][k60], A15["dir"][k15]
        dzT, dzB, szT, szB = A15["dzT"][k15], A15["dzB"][k15], A15["szT"][k15], A15["szB"][k15]
        pdH, pdL = A15["ph"][k15], A15["pl"][k15]

        key = t.astimezone(PH).date()
        if key != day:
            day, W, Lo, R, dayN = key, 0, 0, 0.0, 0
        dayPct = R * risk
        dayStop = dayN >= C["max_trades_per_day"] or dayPct <= -C["stop_day_loss_pct"] or dayPct >= C["stop_day_profit_pct"]
        inSess = s0 <= t.time() < s1
        newsBlk = any(abs((t - nt).total_seconds()) <= C["news_block_min"] * 60 for nt in news)
        canTrade = inSess and not newsBlk and not dayStop

        if dzB is not None and c < dzB:
            deadD = dzT
        if szT is not None and c > szT:
            deadS = szT
        dLive = dzT is not None and (deadD is None or dzT != deadD)
        sLive = szT is not None and (deadS is None or szT != deadS)
        aligned = h1Dir == mDir and mDir != 0
        biasDir = (mDir if aligned else 0) if C["direction_mode"] == "A+ only" else mDir
        grade = "A+" if aligned else "B (vs 1H)" if mDir != 0 else "C"
        eq = (pdH + pdL) / 2 if pdH is not None and pdL is not None else None
        usePD = C["use_premium_discount"]
        pdBuy = (not usePD) or (eq is not None and c < eq)
        pdSell = (not usePD) or (eq is not None and c > eq)

        st0 = st
        tapB = st0 == 0 and canTrade and biasDir == 1 and dLive and l <= dzT and c >= dzB and pdBuy
        tapS = st0 == 0 and canTrade and biasDir == -1 and sLive and h >= szB and c <= szT and pdSell and not tapB
        tapNow = tapB or tapS
        dirNow = 1 if tapB else -1 if tapS else dT
        killArm = st0 in (1, 2) and ((dT == 1 and zB is not None and c < zB) or (dT == -1 and zT is not None and c > zT)
                                     or i - armB > C["setup_expiry_bars"] or biasDir != dT or not canTrade)
        pEH, pEL = ePH[i - 1], ePL[i - 1]
        sweepNow = ((st0 == 1 and not killArm) or tapNow) and (
            (dirNow == 1 and pEL is not None and l < pEL) or (dirNow == -1 and pEH is not None and h > pEH))
        if sweepNow:
            swX = l if dirNow == 1 else h
        elif st0 == 2:
            swX = min(swX, l) if dT == 1 else max(swX, h)
        if sweepNow or (st0 == 2 and (l <= swX if dT == 1 else h >= swX)):
            swB = i
        msNow = st0 == 2 and not killArm and (
            (dT == 1 and pEH is not None and c > pEH) or (dT == -1 and pEL is not None and c < pEL))

        placeNow = skipNow = False
        if msNow:
            j = i - min(max(0, i - swB), 100)
            bT, bB = max(O[j], Cl[j]), min(O[j], Cl[j])
            z5 = C["zone_max_atr_5m"]
            if dT == 1:
                z5T, z5B = max(min(bT, swX + z5 * a), swX + 0.05 * a), swX
            else:
                z5T, z5B = swX, min(max(bB, swX - z5 * a), swX - 0.05 * a)
            enC = (z5T if dT == 1 else z5B) if C["entry_at"] == "Zone edge" else (z5T + z5B) / 2
            slC = z5B - C["sl_buffer_atr"] * a if dT == 1 else z5T + C["sl_buffer_atr"] * a
            riskC = abs(enC - slC)
            tpFix = enC + dT * C["tp_r"] * riskC
            tpZone = (szB if szB is not None and szB > enC else None) if dT == 1 else (dzT if dzT is not None and dzT < enC else None)
            m = C["tp_mode"]
            tpC = tpFix if m == "Fixed R" else tpZone if m == "Next 15m zone" else (
                tpFix if tpZone is None else (max(tpFix, tpZone) if dT == 1 else min(tpFix, tpZone)))
            rrC = abs(tpC - enC) / riskC if riskC > 0 and tpC is not None else 0.0
            totC = math.floor(bal * risk / 100 / ((riskC + C["spread"]) * C["usc_per_dollar_per_lot"]) * 100 + 1e-9) / 100
            nC = max(1, min(C["max_orders"], int(round(totC * 100))))
            lotC = min(C["max_lot"], math.floor(totC / nC * 100 + 1e-9) / 100)
            validEn = enC < c if dT == 1 else enC > c
            placeNow = rrC >= C["min_rr"] and totC >= 0.01 and validEn and canTrade
            skipNow = not placeNow

        fillNow = st0 == 3 and (l <= en if dT == 1 else h >= en)
        cancelNow = st0 == 3 and not fillNow and (i - pB > C["pending_expiry_bars"] or (h >= tp if dT == 1 else l <= tp))
        lossNow = (st0 == 4 or fillNow) and (l <= sl if dT == 1 else h >= sl)
        winNow = st0 == 4 and not lossNow and (h >= tp if dT == 1 else l <= tp)
        W += winNow; Lo += lossNow; dayN += fillNow
        R += -1.0 if lossNow else (rrP if winNow else 0.0)
        if lossNow or winNow:
            trades.append(dict(time=t, r=-1.0 if lossNow else rrP))

        if placeNow: st = 3
        elif skipNow or killArm: st = 0
        elif sweepNow: st = 2
        elif tapNow: st = 1
        elif fillNow: st = 0 if lossNow else 4
        elif cancelNow or lossNow or winNow: st = 0
        if tapNow:
            dT, armB = dirNow, i
            zT, zB = (dzT, dzB) if tapB else (szT, szB)
        if placeNow:
            en, sl, tp, rrP, lotP, nP, pB = enC, slC, tpC, rrC, lotC, nC, i

        # ---- messages (same as v1.3 Telegram style) ----
        side = "BUY" if dT == 1 else "SELL"
        dayTxt = f"Today {'+' if R >= 0 else ''}{R:.1f}R | {dayN}/{C['max_trades_per_day']} trades"
        msgs = []
        if placeNow:
            msgs.append(f"{'🟢' if dT == 1 else '🔴'} [MSE] {side} LIMIT {sym}\nEntry {fp(en)} | SL {fp(sl)} | TP {fp(tp)} ({rrP:.1f}R)\n"
                        f"Lot {lotP:.2f} x{nP} | Expires {C['pending_expiry_bars'] * 5} min | Grade {grade}")
        if fillNow:
            msgs.append(f"✅ [MSE] FILLED {side} {sym} @ {fp(en)}")
        if cancelNow:
            msgs.append(f"⚪ [MSE] CANCEL {side} LIMIT {sym} @ {fp(en)} (expired or TP hit first)")
        if winNow:
            msgs.append(f"🏁 [MSE] WIN +{rrP:.1f}R {sym}\n{dayTxt}")
        if lossNow:
            msgs.append(f"❌ [MSE] LOSS -1R {sym}\n{dayTxt}")
        days[key] = (W, Lo, R, dayN)
        if t.time() == (dt.datetime.combine(t.date(), s1) - dt.timedelta(minutes=5)).time():
            msgs.append(f"📊 [MSE] London closed {key.strftime('%b %d')}: {W}W {Lo}L {'+' if R >= 0 else ''}{R:.1f}R ({dayN} trades)")
        if msgs:
            events.append((t, "\n\n".join(msgs)))
    status = dict(st=st, last=T5[-1], trades=trades)
    return events, days, status


# ---------------- telegram + state ----------------

# ── Council learning loop: journal, live stats, kill switch, weekly drift check ──────────────────
def _cmarket(k):
    return "GOLD" if k == "last_cnl" else k.replace("last_x_", "").upper()


def journal_add(row):
    new = not os.path.exists(JOURNAL) or os.path.getsize(JOURNAL) == 0
    with open(JOURNAL, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["time_utc", "market", "event", "side", "price", "r", "mode"])
        w.writerow(row)


def track_council(state, k, t, msg, C):
    """Log entries/exits, keep live R per market, and run the gold Council kill switch."""
    mk = _cmarket(k)
    K = C.get("council", {}) if k == "last_cnl" else C.get("extra_councils", {}).get(mk.lower(), {})
    mode = "watch" if (K.get("watch", True) or k != "last_cnl" or state.get("cnl_paused")) else "live"
    live = state.setdefault("cnl_live", {})
    state.setdefault("cnl_since", {}).setdefault(mk, t.isoformat())
    for part in msg.split("\n\n"):
        m = re.search(r"(BUY|SELL) NOW \S+ ~([\d.]+)", part)
        if m:
            journal_add([t.isoformat(), mk, "entry", m.group(1), m.group(2), "", mode])
            continue
        if "Trailed SL hit" in part or "STOPPED" in part or "CLOSE NOW" in part:
            r = re.search(r"\(([+-]?\d+\.?\d*)R\)", part)
            if not r:
                continue
            rv = float(r.group(1))
            journal_add([t.isoformat(), mk, "exit", "", "", f"{rv:+.2f}", mode])
            live.setdefault(mk, []).append([t.isoformat(), rv]); live[mk] = live[mk][-400:]
            if k == "last_cnl":
                state["cnl_eq"] = round(state.get("cnl_eq", 0.0) + rv, 2)
                state["cnl_peak"] = max(state.get("cnl_peak", 0.0), state["cnl_eq"])
    ks = C.get("council", {}).get("kill_switch_r", 0)
    if k == "last_cnl" and ks and not state.get("cnl_paused") and state.get("cnl_peak", 0) - state.get("cnl_eq", 0) >= ks:
        state["cnl_paused"] = True
        tg(f"🛑 [COUNCIL] KILL SWITCH: gold Council is {ks:g}R below its best point - worse than its worst drawdown in 4 years of testing. "
           f"It is now WATCH-ONLY. Do not trade it until you review it with Claude.")
    if k == "last_cnl" and state.get("cnl_paused"):
        msg = "👁 [COUNCIL PAUSED - WATCH ONLY] " + msg
    return msg


def drift_report(state, C):
    """Once a week (Monday 9 AM Manila): compare live Council results with what the backtest says is normal."""
    now = dt.datetime.now(UTC)
    wk = now.strftime("%G-W%V")
    if now.weekday() != 0 or now.hour < 1 or state.get("drift_week") == wk:
        return
    state["drift_week"] = wk
    cfgs = {"GOLD": C.get("council", {})}
    cfgs.update({n.upper(): x for n, x in C.get("extra_councils", {}).items() if x.get("on")})
    lines = ["📊 Weekly Council check (live signals vs 4-year backtest)"]
    for mk, K in cfgs.items():
        B = K.get("baseline")
        if not B or not K.get("on", True):
            continue
        tr = state.get("cnl_live", {}).get(mk, [])
        since = dt.datetime.fromisoformat(state.get("cnl_since", {}).get(mk, now.isoformat()))
        months = max((now - since).days / 30.4, 0.01)
        n = len(tr); w = sum(1 for _, r in tr if r > 0)
        eq = pk = dd = 0.0
        for _, r in tr:
            eq += r; pk = max(pk, eq); dd = max(dd, pk - eq)
        last30 = sum(r for ts, r in tr if dt.datetime.fromisoformat(ts) >= now - dt.timedelta(days=30))
        flags = []
        if dd > B["max_dd"]:
            flags.append(f"🔴 drawdown {dd:.1f}R is worse than the worst backtest drawdown ({B['max_dd']}R)")
        if last30 < B["worst_month"]:
            flags.append(f"🟡 last 30 days {last30:+.1f}R is worse than the worst backtest month ({B['worst_month']}R)")
        if n >= 20 and 100 * w / n < B["win"] - 12:
            flags.append(f"🟡 win rate {100 * w / n:.0f}% is well below normal (~{B['win']}%)")
        if months >= 1.5 and not (0.4 * B["trades_mo"] <= n / months <= 2.0 * B["trades_mo"]):
            flags.append(f"🟡 {n / months:.1f} trades/month vs normal ~{B['trades_mo']}")
        head = f"{mk}: {n} closed, {100 * w / max(n, 1):.0f}% wins, {eq:+.1f}R total, DD {dd:.1f}R, last 30d {last30:+.1f}R"
        if n < 10:
            flags.append("⚪ not enough trades yet to judge (need ~10+)")
        lines.append(head + "\n  " + ("\n  ".join(flags) if flags else "🟢 within the normal backtest range"))
    if len(lines) > 1:
        tg("\n\n".join(lines))


def tg(text, chat=None):
    if not TG_TOKEN:
        print("[no TG_TOKEN] " + text)
        return
    r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage", timeout=20,
                      data=dict(chat_id=chat or TG_CHAT, text=text))
    if not r.ok:
        print("Telegram error:", r.text)


def find_chat():
    r = requests.get(f"https://api.telegram.org/bot{TG_TOKEN}/getUpdates", timeout=20).json()
    ids = {}
    for u in r.get("result", []):
        for k in ("message", "channel_post", "my_chat_member"):
            if k in u:
                ch = u[k]["chat"]
                ids[ch["id"]] = ch.get("title") or ch.get("username") or ch.get("first_name")
    if not ids:
        print("No chats found. Post a message in your channel (bot must be admin) or send /start to the bot, then run again.")
    for cid, name in ids.items():
        print(f"FOUND CHAT: {name} -> TG_CHAT_ID = {cid}")
        tg(f"🤖 MSE bot connected. Save this as the TG_CHAT_ID secret: {cid}", chat=cid)


def find_azs_chat(state):
    """AZS channel not saved yet: post its chat id into any NEW chat the bot sees (once per chat)."""
    try:
        r = requests.get(f"https://api.telegram.org/bot{TG_TOKEN}/getUpdates", timeout=20).json()
    except Exception as e:
        print("getUpdates failed:", e); return
    told = set(state.get("azs_told", []))
    for u in r.get("result", []):
        for k in ("message", "channel_post", "my_chat_member"):
            if k in u:
                cid = u[k]["chat"]["id"]
                if str(cid) != str(TG_CHAT) and str(cid) not in told:
                    tg(f"👁 AZS watch channel found. Save this as the TG_CHAT_ID_AZS secret: {cid}", chat=cid)
                    print("FOUND AZS CHAT", cid)
                    told.add(str(cid))
    state["azs_told"] = sorted(told)


EXIT_WORDS = ("STOPPED", "TARGET HIT", "ALL TP HIT", "CLOSE NOW", "Trailed SL")


def _kind(part):
    if part.startswith("🛑"):
        return "info"
    if (" NOW " in part and ("BUY" in part or "SELL" in part)) or "zone touched" in part:
        return "entry"
    if any(w in part for w in EXIT_WORDS):
        return "exit"
    if " TP" in part and " hit" in part:
        return "tp"
    return "info"


def filter_ghost(opn, k, t, msg):
    """Drop TP/close messages for trades whose entry was never posted (replay 'ghost' trades
    caused by data revisions or a moving history window). Parts are processed in order."""
    keep = []
    for part in msg.split("\n\n"):
        kd = _kind(part)
        if kd == "entry":
            opn[k] = t.isoformat()
        elif kd in ("exit", "tp") and not opn.get(k):
            print("skip ghost:", t, part.replace("\n", " | "))
            continue
        if kd == "exit":
            opn.pop(k, None)
        keep.append(part)
    return "\n\n".join(keep)


def seed_open(out, state):
    """First run with ghost filtering: mark trades that are open now and whose entry was already sent."""
    opn = {}
    for t, msg, k in sorted(out, key=lambda x: x[0]):
        if k not in ("last_azc", "last_vpf", "last_azs", "last_cnl") and not k.startswith("last_x_"):
            continue
        for part in msg.split("\n\n"):
            kd = _kind(part)
            if kd == "entry":
                opn[k] = t.isoformat()
            elif kd == "exit":
                opn.pop(k, None)
    last = {k: state.get(k) for k in opn}
    return {k: v for k, v in opn.items() if last[k] and dt.datetime.fromisoformat(v) <= dt.datetime.fromisoformat(last[k])}


def main():
    if TG_TOKEN and not TG_CHAT:
        find_chat()
        return
    if not TD_KEY:
        raise SystemExit("Missing TD_API_KEY secret")
    need5 = C.get("mse_on", True) or (C["ha"].get("on", True) and C["ha"]["timeframe"] == "5min")
    S = C.get("azs", {})
    if S.get("on", False):  # AZS needs 5m: fetch 5m once and build 15m from it (2 credits per run, 800/day free)
        b5 = fetch("5min", 5, 5000)
        b15 = agg15(b5)
    else:
        b5 = fetch("5min", 5, 600) if need5 else None  # skip to save Twelve Data credits (800/day free)
        b15 = fetch("15min", 15, 1500)
    b60 = fetch("1h", 60, 1000)  # 1000 for the COUNCIL (same 1 credit)
    state = json.load(open(STATE)) if os.path.exists(STATE) else {}
    first = not (state.get("last_mse") or state.get("last_ha") or state.get("last_azc") or state.get("last_vpf"))
    out = []
    if C.get("mse_on", True):
        ev, days, status = run(b5, b15, b60)
        out += [(t, m, "last_mse") for t, m in ev]
        state["mse_days"] = {str(k): v for k, v in sorted(days.items())[-5:]}
        state["last_mse_new"] = b5[-1][0].isoformat()
    if C["ha"].get("on", True):
        hb = b5 if C["ha"]["timeframe"] == "5min" else b15
        ev, days = run_ha(hb, b60, C, C["mt5_symbol"])
        out += [(t, m, "last_ha") for t, m in ev]
        state["ha_days"] = {str(k): v for k, v in sorted(days.items())[-5:]}
        state["last_ha_new"] = hb[-1][0].isoformat()
    A = C.get("azc", {})
    V = C.get("vpf", {})
    stop = max(A.get("loss_stop", 0), V.get("loss_stop", 0))
    lossA, lossV = [], []
    evA = evV = []
    daysA = {}
    # AZC and VPF share one daily loss stop: replay both, feeding each the other's losses until stable
    for _ in range(4 if stop else 1):
        if A.get("on", False):
            evA, daysA, trA = run_azc(b15, b60, C, C["mt5_symbol"], ext_losses=lossV)
            newA = [] if A.get("watch") else [x["time"] for x in trA if x["usc"] <= 0]  # watch-only AZC does not block VPF
        else:
            newA = []
        if V.get("on", False):
            evV, trV = run_vpf(b15, C, C["mt5_symbol"], ext_losses=newA)
            newV = [x["time"] for x in trV if x["usc"] <= 0]
        else:
            newV = []
        if newA == lossA and newV == lossV:
            break
        lossA, lossV = newA, newV
    if stop:
        allL = sorted(lossA + lossV)
        for i, t in enumerate(allL):
            d = t.astimezone(PH).date()
            if not A.get("watch") and sum(1 for x in allL[:i + 1] if x.astimezone(PH).date() == d) == stop:
                out.append((t, f"🛑 {stop} losses today (AZC + VPF) - no new trades until tomorrow. Open trades: keep SL/TP.", "last_azc"))
    if A.get("on", False):
        out += [(t, m, "last_azc") for t, m in evA]
        state["azc_days"] = {str(k): v for k, v in sorted(daysA.items())[-5:]}
        state["last_azc_new"] = b15[-1][0].isoformat()
        if not state.get("last_azc"):
            state["last_azc"] = b15[-1][0].isoformat()
            tg(f"🤖 [AZC] signals online: 15m {A['sessions']}, min score {A['min_score']}, {A['max_orders']} order to {A['max_r']}R, risk {A['risk_pct']}% ({C['mt5_symbol']})")
    if V.get("on", False):
        out += [(t, m, "last_vpf") for t, m in evV]
        state["last_vpf_new"] = b15[-1][0].isoformat()
        if not state.get("last_vpf"):
            state["last_vpf"] = b15[-1][0].isoformat()
            tg(f"🤖 [VPF] signals online: 15m {V['sessions']}, swing {V['swing']}, {V['min_bos']} BoS, target = the high/low, risk {V['risk_pct']}% ({C['mt5_symbol']})")
    if stop and state.get("loss_stop_on") != stop:
        state["loss_stop_on"] = stop
        tg(f"🛑 New rule: after {stop} losing trades in one day (AZC + VPF together), no new trades until the next day (Manila time).")
    K = C.get("council", {})
    if K.get("on", False):
        ev, _ = run_council(b60, C, C["mt5_symbol"])
        out += [(t, m, "last_cnl") for t, m in ev]
        state["last_cnl_new"] = b60[-1][0].isoformat()
        if not state.get("last_cnl"):
            state["last_cnl"] = b60[-1][0].isoformat()
            tg(f"🤖 {K.get('tag', '[COUNCIL]')} online: 7 agents vote on 1H gold (4H context), entry when {K['min_votes']}+ of 6 agree, "
               f"stop {K['stop_atr']:g} ATR trailing {K['trail_atr']:g} ATR, risk {K['risk_pct']}%" + (" - WATCH ONLY, do not trade yet" if K.get("watch") else ""),
               chat=(TG_CHAT_AZS or None) if K.get("watch") else None)
    X = C.get("extra_councils", {})  # BTC / NAS100 watch councils: 1H data fetched once per hour (2 credits/hour)
    hr = dt.datetime.now(UTC).strftime("%Y-%m-%d %H")
    if any(v.get("on") for v in X.values()) and state.get("xc_hour") != hr:
        state["xc_hour"] = hr
        for name, xc in X.items():
            if not xc.get("on"):
                continue
            try:
                raw = fetch("1h", 60, 1000, xc["data_symbol"])
            except SystemExit as err:
                print("extra council", name, err); continue
            bx = []
            for bar in raw:  # drop broken candles (bad ticks seen in crypto history)
                ref = bx[-1][4] if bx else bar[4]
                if min(bar[1:]) > 0 and (bar[2] - bar[3]) / ref <= 0.15 and abs(bar[4] - ref) / ref <= 0.15:
                    bx.append(bar)
            Cx = dict(C); Cx["spread"] = xc["spread"]
            Px = dict(C.get("council", {})); Px.update(xc); Px["no_lot"] = True; Px["watch"] = True
            ev, _ = council_sim(bx, Cx, Px, xc["mt5_symbol"])
            key = "last_x_" + name
            out += [(t, mm, key) for t, mm in ev]
            state[key + "_new"] = bx[-1][0].isoformat()
            if not state.get(key):
                state[key] = bx[-1][0].isoformat()
                tg(f"🤖 {xc['tag']} online: 1H council, entries {xc['entry_utc'][0]:02d}-{xc['entry_utc'][1]:02d} UTC - WATCH ONLY, do not trade yet", chat=TG_CHAT_AZS or None)
    if S.get("on", False):
        ev, _, _ = run_azc(b5, b60, C, C["mt5_symbol"], key="azs")
        out += [(t, m, "last_azs") for t, m in ev]
        state["last_azs_new"] = b5[-1][0].isoformat()
        if not TG_CHAT_AZS and TG_TOKEN:
            find_azs_chat(state)
        if not state.get("last_azs"):
            state["last_azs"] = b5[-1][0].isoformat()
        if state.get("azs_chat") != (TG_CHAT_AZS or "main"):
            state["azs_chat"] = TG_CHAT_AZS or "main"
            tg(f"👁 [AZS] WATCH-ONLY scalp signals online: 5m {S['sessions']}, tap + CHoCH, TP {S['max_r']}R (test - do not trade yet)", chat=TG_CHAT_AZS or None)
    if first:
        on = [n for n, f in (("MSE", C.get("mse_on", True)), ("HA", C["ha"].get("on", True)), ("AZC", A.get("on", False)), ("VPF", V.get("on", False))) if f]
        tg(f"🤖 Bot online: {' + '.join(on)} ({C['mt5_symbol']})")
    else:
        NW = C.get("news", {})
        events = news.alerts(state, NW, tg) if NW.get("on", False) else []
        nowu = dt.datetime.now(UTC)
        if "open_sent" not in state:
            state["open_sent"] = seed_open(out, state)
        for t, msg, k in sorted(out, key=lambda x: x[0]):
            last = state.get(k)
            if last and t > dt.datetime.fromisoformat(last):
                e = news.in_window(nowu, events, NW.get("window_min", 15)) if events else None
                if e and ("NOW" in msg or "LIMIT" in msg or "zone touched" in msg):
                    msg = f"⚠️ NEWS WINDOW ({e['cur']} {e['title']}) - SKIP this signal, log it as 'news skip'\n\n" + msg
                if k in ("last_azc", "last_vpf", "last_azs", "last_cnl") or k.startswith("last_x_"):
                    msg = filter_ghost(state.setdefault("open_sent", {}), k, t, msg)
                    if not msg:
                        continue
                if k == "last_cnl" or k.startswith("last_x_"):
                    msg = track_council(state, k, t, msg, C)
                if k == "last_vpf":  # VPF kill switch: track live R of sent exits; pause after falling X R below the peak
                    ks = V.get("kill_switch_r", 0)
                    for mm in (m2 for p in msg.split("\n\n") if _kind(p) == "exit" for m2 in re.finditer(r"\(([+-]?\d+\.?\d*)R\)", p)):
                        state["vpf_eq"] = round(state.get("vpf_eq", 0.0) + float(mm.group(1)), 2)
                        state["vpf_peak"] = max(state.get("vpf_peak", 0.0), state["vpf_eq"])
                    if ks and not state.get("vpf_paused") and state.get("vpf_peak", 0) - state.get("vpf_eq", 0) >= ks:
                        state["vpf_paused"] = True
                        tg(f"🛑 [VPF] KILL SWITCH: VPF is {ks:g}R below its best point since tracking began. "
                           f"VPF is now WATCH-ONLY (signals go to the watch channel). Do not trade VPF until you review it with Claude.")
                    if state.get("vpf_paused"):
                        msg = "👁 [VPF PAUSED - WATCH ONLY] " + msg
                print(t, msg.replace("\n", " | "))
                tg(msg, chat=(TG_CHAT_AZS or None) if (k == "last_azs" or (k == "last_azc" and A.get("watch")) or (k == "last_cnl" and (K.get("watch") or state.get("cnl_paused"))) or (k == "last_vpf" and state.get("vpf_paused")) or k.startswith("last_x_")) else None)
        drift_report(state, C)
    for k in ["last_mse", "last_ha", "last_azc", "last_vpf", "last_azs", "last_cnl"] + ["last_x_" + n for n in C.get("extra_councils", {})]:
        if state.get(k + "_new"):
            state[k] = state.pop(k + "_new")
    json.dump(state, open(STATE, "w"), indent=1)
    print(f"OK. {len(out)} events in replay window")


if __name__ == "__main__":
    main()
