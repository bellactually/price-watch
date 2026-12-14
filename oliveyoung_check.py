"""Olive Young Korea half-price watch: sends a phone alert via ntfy when any watched
option is at or under 50% of its original price on oliveyoung.co.kr.
Prices are converted to VND at Vietcombank's KRW selling rate.
Runs twice a day in GitHub Actions; alerts after 2 failed runs in a row and again
when checks work again."""
import datetime
import html as htmllib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

DETAIL = "https://www.oliveyoung.co.kr/store/goods/getGoodsDetail.do?goodsNo={}"

# goodsNo, short name for the alert, which options count (None = every option)
WATCH = [
    ("A000000210065", "Missha BB Cream shade 21", lambda o: "21호" in o),
    ("A000000253091", "Banila Co Finish Pact 6.5g", None),
    ("A000000203726", "Clean it Zero Original 25ml", None),
    ("A000000235510", "Dr. Althea 345 Mist 60ml", None),
    ("A000000221757", "Studio17 Dual Blush Brush", lambda o: "블러셔 브러쉬" in o),
    ("A000000221757", "Studio17 Dual Blending Stick", lambda o: "블렌딩 스틱" in o),
]
# Short English names for options, so the alert stays readable
OPTION_EN = [("리뉴얼 21호", "21 set"), ("21호", "21"), ("화이트", "White"), ("블루", "Blue"),
             ("라벤더", "Lavender"), ("핑크", "Pink"), ("치크 증정", "with blush gift")]

THRESHOLD = 0.5
FALLBACK_RATE = 20.48  # VND per KRW, used only if Vietcombank can't be read and no saved rate
STATE_FILE = os.environ.get("OY_STATE_FILE", "oliveyoung_state.json")
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")
TEST_ALERT = os.environ.get("TEST_ALERT", "").lower() == "true"
FAIL_ALERT_AFTER = 2  # failed runs in a row (about a day) before the phone is told
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def krw(v):
    return f"{int(v):,}₩"


def vnd(v):
    return f"{int(round(v, -3)):,}đ"


def notify(title, message, click, priority=3):
    print(f"ALERT [{priority}] {title}: {message}", flush=True)
    if not NTFY_TOPIC:
        print("NTFY_TOPIC not set, alert not sent")
        return
    body = json.dumps({"topic": NTFY_TOPIC, "title": title, "message": message,
                       "priority": priority, "click": click}).encode("utf-8")
    req = urllib.request.Request("https://ntfy.sh/", data=body,
                                 headers={"Content-Type": "application/json"})
    for attempt in range(2):
        try:
            urllib.request.urlopen(req, timeout=20).read()
            return
        except Exception as exc:
            print(f"ntfy failed ({exc})")
            time.sleep(5)


def get(url, accept="text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Accept": accept,
        "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", "replace")


PUSH_RE = re.compile(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)')


def parse_options(page, goods_no):
    """Options live in the page's embedded Next.js data as
    {"optionNumber", "optionName", "salePrice" (original), "finalPrice", "soldOutFlag"}."""
    flight = "".join(json.loads('"' + s + '"') for s in PUSH_RE.findall(page))
    dec = json.JSONDecoder()
    for m in re.finditer(r'"options":\[', flight):
        try:
            arr, _ = dec.raw_decode(flight, m.end() - 1)
        except ValueError:
            continue
        if arr and isinstance(arr[0], dict) and arr[0].get("goodsNumber") == goods_no \
                and "finalPrice" in arr[0]:
            return [{"no": o.get("optionNumber"),
                     "name": (o.get("optionName") or "").strip(),
                     "orig": int(o["salePrice"]), "now": int(o["finalPrice"]),
                     "sold_out": bool(o.get("soldOutFlag"))} for o in arr]
    # Fallback: the product-level price tags (cheapest option)
    o = re.search(r'eg:originalPrice" content="(\d+)"', page)
    s = re.search(r'eg:salePrice" content="(\d+)"', page)
    if o and s:
        return [{"no": "000", "name": "", "orig": int(o.group(1)),
                 "now": int(s.group(1)), "sold_out": False}]
    title = re.search(r"<title>(.*?)</title>", page, re.S)
    raise RuntimeError(f"no prices on page ({htmllib.unescape(title.group(1)).strip()[:60] if title else 'no title'})")


def read_product(goods_no):
    last = None
    for attempt in range(3):
        try:
            return parse_options(get(DETAIL.format(goods_no)), goods_no)
        except urllib.error.HTTPError as exc:
            last = f"HTTP {exc.code}"
        except Exception as exc:
            last = str(exc)[:120]
        print(f"{goods_no} attempt {attempt + 1} failed: {last}", flush=True)
        time.sleep(20 * (attempt + 1))
    raise RuntimeError(f"{goods_no}: {last}")


def vcb_rate():
    """Vietcombank's KRW selling rate (VND per 1 KRW)."""
    today = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=7)).date()
    try:
        data = json.loads(get(f"https://www.vietcombank.com.vn/api/exchangerates?date={today}",
                              "application/json"))
        for row in data.get("Data", []):
            if row.get("currencyCode") == "KRW":
                return float(str(row["sell"]).replace(",", "")), today.isoformat()
    except Exception as exc:
        print(f"Vietcombank JSON failed: {exc}")
    try:
        xml = get("https://portal.vietcombank.com.vn/Usercontrols/TVPortal.TyGia/pXML.aspx")
        m = re.search(r'CurrencyCode="KRW"[^>]*Sell="([\d.,]+)"', xml)
        if m:
            return float(m.group(1).replace(",", "")), today.isoformat()
    except Exception as exc:
        print(f"Vietcombank XML failed: {exc}")
    return None, None


def english(option):
    for ko, en in OPTION_EN:
        if ko in option:
            return en
    return ""


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, sort_keys=True, ensure_ascii=False)
        f.write("\n")


def main():
    state = load_state()
    readings, errors = {}, []
    labels = {}
    for g, label, _ in WATCH:
        labels.setdefault(g, label)
    for goods_no in sorted(labels):
        try:
            readings[goods_no] = read_product(goods_no)
        except Exception as exc:
            errors.append((goods_no, str(exc)))
        time.sleep(4)

    if not readings:
        state["fail_count"] = state.get("fail_count", 0) + 1
        why = errors[0][1] if errors else "unknown"
        print(f"All reads failed ({state['fail_count']} runs in a row): {why}")
        if TEST_ALERT:
            notify("Olive Young watch test: FAILED", f"Couldn't read Olive Young: {why}"[:200],
                   DETAIL.format(WATCH[0][0]), 4)
        elif state["fail_count"] >= FAIL_ALERT_AFTER and not state.get("failing"):
            notify("Olive Young watch can't read the site",
                   "Last 2 checks failed. It keeps trying and will tell you when it's back.",
                   "https://github.com/bellactually/price-watch/actions", 3)
            state["failing"] = True
        save_state(state)
        return 0

    if state.get("failing"):
        notify("Olive Young watch is back", "Checks are working again.",
               "https://www.oliveyoung.co.kr", 2)
    state["failing"] = False
    state["fail_count"] = 0
    # A single product that keeps failing (page moved or removed) gets its own alert
    pf = state.setdefault("product_fail", {})
    for g in labels:
        if g in readings:
            if pf.get(g, 0) >= FAIL_ALERT_AFTER:
                notify("Olive Young watch is back", f"{labels[g]} can be read again.",
                       DETAIL.format(g), 2)
            pf.pop(g, None)
    for g, why in errors:
        pf[g] = pf.get(g, 0) + 1
        print(f"{labels[g]} failed ({pf[g]} runs in a row): {why}")
        if pf[g] == FAIL_ALERT_AFTER:
            notify("Olive Young watch: one product unreadable",
                   f"{labels[g]} failed 2 checks in a row. It keeps trying.", DETAIL.format(g), 3)

    rate, rate_day = vcb_rate()
    if rate:
        state["rate"], state["rate_day"] = rate, rate_day
    rate = state.get("rate") or FALLBACK_RATE
    print(f"Rate used: {rate} VND/KRW ({state.get('rate_day', 'fallback')})")

    hits, lines = [], []
    for goods_no, label, wanted in WATCH:
        for o in readings.get(goods_no, []):
            if wanted and not wanted(o["name"]):
                continue
            pct = 100 - round(o["now"] * 100 / o["orig"]) if o["orig"] else 0
            print(f"{label} | {o['name']} | {o['orig']} -> {o['now']} ({pct}% off)"
                  f"{' SOLD OUT' if o['sold_out'] else ''}")
            if o["orig"] and o["now"] <= o["orig"] * THRESHOLD:
                hits.append((goods_no, label, o, pct))

    signature = sorted(f"{g}-{o['no']}-{o['now']}-{o['sold_out']}" for g, _, o, _ in hits)
    if hits and (signature != state.get("last_hit") or TEST_ALERT):
        for g, label, o, pct in hits:
            shade = english(o["name"])
            name = f"{label} ({shade})" if shade else label
            stock = " SOLD OUT" if o["sold_out"] else ""
            lines.append(f"{name}: {krw(o['now'])} ≈ {vnd(o['now'] * rate)} "
                         f"(was {krw(o['orig'])}, -{pct}%){stock}")
        title = (f"Olive Young -50%: {hits[0][1]}" if len({h[1] for h in hits}) == 1
                 else f"Olive Young -50%: {len({h[1] for h in hits})} items")
        notify(title[:100], "\n".join(lines)[:900], DETAIL.format(hits[0][0]), 4)
    state["last_hit"] = signature

    if TEST_ALERT and not hits:
        g, label, wanted = WATCH[0]
        o = next((x for x in readings.get(g, []) if not wanted or wanted(x["name"])), None)
        sample = (f" e.g. {label}: {krw(o['now'])} ≈ {vnd(o['now'] * rate)} (was {krw(o['orig'])})"
                  if o else "")
        notify("Olive Young watch test",
               f"Working. Nothing at half price yet.{sample}. Rate {rate:g}đ/₩.",
               DETAIL.format(g), 3)

    save_state(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
