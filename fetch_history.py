"""One-time history download for long backtests (run by the 'History' workflow, not the bot).
Pages Twelve Data backwards 5000 candles at a time and saves CSVs into data/.
v2: 4 years of gold + silver, 15m and 1h. Uses about 70 API credits in total (free plan: 800/day, 8/min), so it waits 9 s between requests."""
import csv, datetime as dt, json, os, time
import requests

ROOT = os.path.dirname(os.path.abspath(__file__))
C = json.load(open(os.path.join(ROOT, "config.json")))
KEY = os.environ.get("TD_API_KEY", "")
MONTHS = int(os.environ.get("MONTHS", "48"))
os.makedirs(os.path.join(ROOT, "data"), exist_ok=True)


def pull(interval, fname, symbol=None):
    start = dt.datetime.utcnow() - dt.timedelta(days=31 * MONTHS)
    end, rows, calls = None, {}, 0
    while calls < 60:
        p = dict(symbol=symbol or C["data_symbol"], interval=interval, outputsize=5000, timezone="UTC", apikey=KEY, order="desc")
        if end:
            p["end_date"] = end
        r = requests.get("https://api.twelvedata.com/time_series", params=p, timeout=60).json()
        calls += 1
        if r.get("status") != "ok" or not r.get("values"):
            print(interval, "stop:", r.get("message", "no more data"))
            break
        vals = r["values"]
        for v in vals:
            rows[v["datetime"]] = (v["open"], v["high"], v["low"], v["close"])
        oldest = vals[-1]["datetime"]
        print(interval, len(vals), "candles, oldest", oldest)
        if dt.datetime.strptime(oldest[:19], "%Y-%m-%d %H:%M:%S") <= start or len(vals) < 5000:
            break
        end = (dt.datetime.strptime(oldest[:19], "%Y-%m-%d %H:%M:%S") - dt.timedelta(seconds=1)).strftime("%Y-%m-%d %H:%M:%S")
        time.sleep(9)
    with open(os.path.join(ROOT, "data", fname), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["time", "open", "high", "low", "close"])
        for k in sorted(rows):
            w.writerow([k, *rows[k]])
    print("saved", fname, len(rows), "rows")
    time.sleep(9)


pull("15min", "xau_15m_long.csv")
pull("1h", "xau_1h_long.csv")
pull("15min", "xag_15m_long.csv", "XAG/USD")
pull("1h", "xag_1h_long.csv", "XAG/USD")
