"""Claude bonus watch: sends a phone alert via ntfy when Anthropic raises, doubles or resets
Claude's usage limits (e.g. the 25-31 December 2025 holiday boost).
Reads Claude's official change log feed, Bing News and Hacker News, twice a day, in GitHub Actions.
Each story is alerted once; also alerts if every source fails 4 runs in a row (about 2 days)."""
import datetime
import email.utils
import html
import json
import os
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET

OFFICIAL = "https://claude.com/changelog/rss.xml"
# Google News blocks GitHub's machines, so news comes from Bing News and Hacker News
NEWS_FEEDS = [
    "https://www.bing.com/news/search?format=rss&qft=sortbydate%3d%221%22&q=Claude+usage+limits+doubled",
    "https://www.bing.com/news/search?format=rss&qft=sortbydate%3d%221%22&q=Anthropic+Claude+holiday+usage+boost",
    "https://hnrss.org/newest?q=Claude+usage+limits",
]
USAGE_PAGE = "https://claude.ai/settings/usage"
STATE_FILE = os.environ.get("BONUS_STATE_FILE", "claude_bonus_state.json")
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")
TEST_ALERT = os.environ.get("TEST_ALERT", "").lower() == "true"
MAX_AGE_DAYS = 4        # older stories are ignored, so last year's boost never alerts
FAIL_ALERT_AFTER = 4
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"

LIMIT = r"(?:usage|rate|session|weekly|five-hour|5-hour|message)[\w\s'-]{0,25}(?:limits?|allowances?)|usage"
GOOD = (r"doubl\w*|tripl\w*|2x|3x|twice|boost\w*|bonus\w*|rais\w*|increas\w*|higher|extra|"
        r"more usage|reset(?:s|ting)?\b|holiday")
BAD = (r"\?|how to|explained|guide|tips|best|alternatives?|vs\.?|last year|"
       r"2025|credits? (?:pack|price)|enterprise only|api rate")


def wanted(title, body="", official=False):
    """True when a story is about higher, doubled or reset limits."""
    t = title.lower()
    if not official and (re.search(BAD, t) or not re.search(r"claude|anthropic", t)):
        return False
    text = t if not official else f"{t}. {body.lower()}"
    for sentence in re.split(r"(?<=[.!])\s+", text):
        if re.search(LIMIT, sentence) and re.search(GOOD, sentence):
            if official and re.search(r"spend limit|api|console|admin|enterprise", sentence) \
                    and not re.search(r"\bpro\b|\bmax\b|paid plans", sentence):
                continue
            return True
    return False


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/rss+xml,*/*"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.read()
        except Exception as exc:
            print(f"{url[:60]} attempt {attempt + 1} failed: {exc}", flush=True)
            time.sleep(10 * (attempt + 1))
    raise RuntimeError(url)


def stories(xml, now):
    for item in ET.fromstring(xml).iter("item"):
        date = item.findtext("pubDate")
        try:
            when = email.utils.parsedate_to_datetime(date)
            if when.tzinfo is None:
                when = when.replace(tzinfo=datetime.timezone.utc)
        except (TypeError, ValueError):
            continue
        if now - when > datetime.timedelta(days=MAX_AGE_DAYS):
            continue
        body = html.unescape(re.sub(r"<[^>]+>", " ", html.unescape(item.findtext("description") or "")))
        yield {"title": (item.findtext("title") or "").strip(), "link": item.findtext("link") or "",
               "body": re.sub(r"\s+", " ", body)[:1500]}


def notify(title, message, click, priority=4):
    print(f"ALERT [{priority}] {title}: {message}", flush=True)
    if not NTFY_TOPIC:
        print("NTFY_TOPIC not set, alert not sent")
        return
    body = json.dumps({"topic": NTFY_TOPIC, "title": title, "message": message,
                       "priority": priority, "click": click}).encode("utf-8")
    req = urllib.request.Request("https://ntfy.sh/", data=body, headers={"Content-Type": "application/json"})
    for _ in range(2):
        try:
            urllib.request.urlopen(req, timeout=20).read()
            return
        except Exception as exc:
            print(f"ntfy failed ({exc})")
            time.sleep(5)


def main():
    if TEST_ALERT:
        notify("Claude bonus watch: test", "This is working. You'll get one alert when Claude's usage "
               "limits are doubled, raised or reset. Nothing to do now.", USAGE_PAGE, 3)
        return
    try:
        with open(STATE_FILE, encoding="utf-8") as fh:
            state = json.load(fh)
    except (OSError, ValueError):
        state = {"seen": [], "fails": 0}
    now = datetime.datetime.now(datetime.timezone.utc)
    feeds = [(OFFICIAL, True)] + [(u, False) for u in NEWS_FEEDS]
    hits, ok = [], 0
    for url, official in feeds:
        try:
            found = list(stories(get(url), now))
            ok += 1
        except Exception as exc:
            print(f"Source failed: {exc}")
            continue
        print(f"{'official' if official else 'news'}: {len(found)} recent stories")
        for s in found:
            key = re.sub(r"\W+", " ", s["title"].lower()).strip()[:90]
            if wanted(s["title"], s["body"], official) and key not in state["seen"]:
                hits.append((official, s))
                state["seen"].append(key)
    if hits:
        hits.sort(key=lambda h: not h[0])
        official, top = hits[0]
        more = f" (+{len(hits) - 1} more)" if len(hits) > 1 else ""
        notify("Claude limits may be higher now" if not official else "Claude limits changed (official)",
               f"{top['title']}{more}. Good time for big Claude jobs. Tap to check your Usage page.", USAGE_PAGE)
        for _, s in hits:
            print("-", s["title"], s["link"])
    state["fails"] = 0 if ok else state.get("fails", 0) + 1
    if state["fails"] == FAIL_ALERT_AFTER:
        notify("Claude bonus watch isn't working", "It couldn't read any source for about 2 days. "
               "Ask Claude to fix it.", "https://github.com/bellactually/price-watch/actions", 3)
    state["seen"] = state["seen"][-200:]
    with open(STATE_FILE, "w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False, indent=1)
    sys.exit(0)


if __name__ == "__main__":
    main()
