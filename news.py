"""High-impact news alerts for the Telegram bot (free Forex Factory weekly calendar feed).
- Weekly list of high-impact USD events (Manila time) once per week.
- Warning ~X minutes before each event: no new trades.
- Signals that fire inside the news window get a 'NEWS - skip' warning on top.
"""
import datetime as dt
import requests

FEED = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
PH = dt.timezone(dt.timedelta(hours=8))


def load(state, N):
    """Fetch the week's calendar at most every 6 hours; cache in state."""
    now = dt.datetime.now(dt.timezone.utc)
    cache = state.get("news_cache", {})
    fetched = cache.get("at")
    if not fetched or now - dt.datetime.fromisoformat(fetched) > dt.timedelta(hours=6):
        try:
            raw = requests.get(FEED, timeout=20, headers={"User-Agent": "mse-bot"}).json()
            ev = []
            for e in raw:
                if e.get("impact") in N["impact"] and e.get("country") in N["currencies"]:
                    t = dt.datetime.fromisoformat(e["date"]).astimezone(dt.timezone.utc)
                    ev.append(dict(t=t.isoformat(), title=e.get("title", ""), cur=e.get("country", ""),
                                   fc=e.get("forecast", ""), prev=e.get("previous", "")))
            cache = dict(at=now.isoformat(), events=ev)
            state["news_cache"] = cache
        except Exception as ex:
            print("News feed failed:", ex)
    return [dict(e, t=dt.datetime.fromisoformat(e["t"])) for e in cache.get("events", [])]


def in_window(t, events, mins):
    w = dt.timedelta(minutes=mins)
    for e in events:
        if e["t"] - w <= t <= e["t"] + w:
            return e
    return None


def alerts(state, N, tg):
    """Weekly list + pre-event warnings. Returns the event list for tagging signals."""
    events = load(state, N)
    now = dt.datetime.now(dt.timezone.utc)
    if not events:
        return events
    wk = min(e["t"] for e in events).astimezone(PH).strftime("%G-W%V")
    if state.get("news_week") != wk:
        lines = [f"📅 HIGH-IMPACT NEWS THIS WEEK (Manila time) - no new trades {N['window_min']} min before/after"]
        for e in sorted(events, key=lambda x: x["t"]):
            if e["t"] >= now:
                lines.append(f"• {e['t'].astimezone(PH):%a %b %d %I:%M %p} - {e['cur']} {e['title']}")
        if len(lines) == 1:
            lines.append("No more high-impact events this week.")
        tg("\n".join(lines))
        state["news_week"] = wk
    warned = set(state.get("news_warned", []))
    lead = dt.timedelta(minutes=N["warn_min"])
    groups = {}
    for e in events:
        if e["t"] - lead <= now < e["t"] and e["t"].isoformat() not in warned:
            groups.setdefault(e["t"], []).append(e)
    for t, grp in sorted(groups.items()):
        end = (t + dt.timedelta(minutes=N["window_min"])).astimezone(PH)
        names = "\n".join(f"• {e['cur']} {e['title']}" + (f" (forecast {e['fc']}, previous {e['prev']})" if e['fc'] or e['prev'] else "") for e in grp)
        tg(f"⚠️ NEWS at {t.astimezone(PH):%I:%M %p}:\n{names}\nNo new trades until {end:%I:%M %p}. Open trades: keep SL/TP as they are.")
        warned.add(t.isoformat())
    state["news_warned"] = sorted(warned)[-50:]
    return events
