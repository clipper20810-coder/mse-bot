"""Quarterly Council re-check (run by the 'Council re-check' workflow, not the bot).
Downloads fresh 1H data for gold, BTC and NAS100 (QQQ), re-runs the Council with the CURRENT settings,
tests nearby settings to see if we are still on a plateau, and posts a report to Telegram.
It never changes config.json - decisions are made by Akie + Claude. Uses about 25 API credits."""
import copy, datetime as dt, json, os, time
import requests
from council_strategy import simulate

ROOT = os.path.dirname(os.path.abspath(__file__))
C = json.load(open(os.path.join(ROOT, "config.json")))
KEY = os.environ.get("TD_API_KEY", ""); TG_TOKEN = os.environ.get("TG_TOKEN", ""); TG_CHAT = os.environ.get("TG_CHAT_ID", "")
UTC = dt.timezone.utc
MONTHS = 48


def pull(symbol):
    start = dt.datetime.now(UTC) - dt.timedelta(days=31 * MONTHS)
    end, rows = None, {}
    for _ in range(15):
        p = dict(symbol=symbol, interval="1h", outputsize=5000, timezone="UTC", apikey=KEY, order="desc")
        if end: p["end_date"] = end
        r = requests.get("https://api.twelvedata.com/time_series", params=p, timeout=60).json()
        if r.get("status") != "ok" or not r.get("values"):
            break
        for v in r["values"]:
            rows[v["datetime"]] = v
        oldest = dt.datetime.strptime(r["values"][-1]["datetime"][:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
        if oldest <= start or len(r["values"]) < 5000:
            break
        end = (oldest - dt.timedelta(seconds=1)).strftime("%Y-%m-%d %H:%M:%S")
        time.sleep(9)
    bars = []
    for k in sorted(rows):
        v = rows[k]; t = dt.datetime.strptime(k[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
        b = (t, float(v["open"]), float(v["high"]), float(v["low"]), float(v["close"]))
        ref = bars[-1][4] if bars else b[4]
        if min(b[1:]) > 0 and (b[2] - b[3]) / ref <= 0.15 and abs(b[4] - ref) / ref <= 0.15:   # drop broken candles
            bars.append(b)
    time.sleep(9)
    return bars[:-1]


def stats(tr, since=None):
    tr = [x for x in tr if since is None or x["time"] >= since]
    n = len(tr); w = sum(1 for x in tr if x["r"] > 0)
    eq = pk = dd = 0.0
    for x in tr:
        eq += x["r"]; pk = max(pk, eq); dd = max(dd, pk - eq)
    return n, (100 * w / n if n else 0), eq, dd


def check(name, symbol, Cx, P):
    bars = pull(symbol)
    if len(bars) < 3000:
        return f"{name}: not enough data ({len(bars)} candles) - skipped"
    now = bars[-1][0]
    _, tr = simulate(bars, Cx, P, symbol)
    full = stats(tr); y1 = stats(tr, now - dt.timedelta(days=365)); q = stats(tr, now - dt.timedelta(days=92))
    grid, good = [], 0
    for mv in (2, 3, 4):
        for tk in (3.0, 4.0, 5.0):
            Pg = dict(P); Pg["min_votes"] = mv; Pg["trail_atr"] = tk
            _, tg_ = simulate(bars, Cx, Pg, symbol)
            r = stats(tg_, now - dt.timedelta(days=730))[2]
            grid.append((mv, tk, r)); good += r > 0
    cur = [g for g in grid if g[0] == P["min_votes"] and g[1] == P["trail_atr"]][0][2]
    rank = sorted((g[2] for g in grid), reverse=True).index(cur) + 1
    if full[2] <= 0 or good <= 4:
        verdict = "🔴 settings no longer hold up - review with Claude before trading"
    elif y1[2] <= 0 or good <= 6:
        verdict = "🟡 weaker lately - keep watching, review with Claude"
    else:
        verdict = "🟢 still healthy - no change needed"
    return (f"{name}: {verdict}\n"
            f"  4 years: {full[0]} trades, {full[1]:.0f}% wins, {full[2]:+.1f}R, worst DD {full[3]:.1f}R\n"
            f"  last 12 months: {y1[0]} trades, {y1[2]:+.1f}R | last 3 months: {q[0]} trades, {q[2]:+.1f}R\n"
            f"  nearby settings (last 2 years): {good}/9 profitable, current settings rank {rank}/9")


def main():
    K = copy.deepcopy(C["council"]); K["watch"] = False; K["no_lot"] = True
    out = [f"🔬 Quarterly Council re-check ({dt.datetime.now(UTC):%b %Y}) - report only, nothing was changed"]
    out.append(check("GOLD", C["data_symbol"], C, K))
    for name, xc in C.get("extra_councils", {}).items():
        if not xc.get("on"): continue
        Cx = dict(C); Cx["spread"] = xc["spread"]
        Px = copy.deepcopy(C["council"]); Px.update(xc); Px["no_lot"] = True; Px["watch"] = False
        out.append(check(name.upper(), xc["data_symbol"], Cx, Px))
    text = "\n\n".join(out)
    print(text)
    os.makedirs(os.path.join(ROOT, "data"), exist_ok=True)
    open(os.path.join(ROOT, "data", f"recheck_{dt.datetime.now(UTC):%Y-%m}.txt"), "w").write(text + "\n")
    if TG_TOKEN and TG_CHAT:
        requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage", timeout=20, data=dict(chat_id=TG_CHAT, text=text))


if __name__ == "__main__":
    main()
