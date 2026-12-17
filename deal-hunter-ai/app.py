import os, re, sqlite3, hashlib, logging
from datetime import datetime, timezone
from urllib.parse import urlparse
import requests
import feedparser
import yaml

DB_PATH = os.getenv("DB_PATH", "deals.sqlite3")
CONFIG_PATH = os.getenv("CONFIG_PATH", "config.yml")
TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
MIN_DISCOUNT = float(os.getenv("MIN_DISCOUNT_PERCENT", "35"))
MAX_ALERTS = int(os.getenv("MAX_ALERTS_PER_RUN", "10"))

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

PRICE_RE = re.compile(r'(?<!\w)(€\s*)?(\d[\d\s.,]{0,10})\s*(€|eur|czk|kč)?(?!\w)', re.I)

def parse_price(text):
    if not text:
        return None, None
    m = PRICE_RE.search(text.replace("\xa0", " "))
    if not m:
        return None, None
    currency_token = (m.group(1) or m.group(3) or "").strip().lower()
    if not currency_token:
        return None, None
    raw = re.sub(r"\s+", "", m.group(2))
    # For common formats: 1 299, 1.299, 1299, 1299,50
    if "," in raw and raw.rfind(",") > raw.rfind("."):
        raw = raw.replace(".", "").replace(",", ".")
    elif raw.count(".") > 1:
        raw = raw.replace(".", "")
    elif "." in raw and len(raw.rsplit(".", 1)[-1]) == 3:
        raw = raw.replace(".", "")
    try:
        value = float(raw)
    except ValueError:
        return None, None
    currency = "EUR" if currency_token in ("€", "eur") else "CZK"
    return value, currency

def normalize_item(entry, source_name):
    title = (getattr(entry, "title", "") or "").strip()
    summary = re.sub(r"<[^>]+>", " ", getattr(entry, "summary", "") or "")
    link = getattr(entry, "link", "") or ""
    text = f"{title} {summary}"
    price, currency = parse_price(text)
    uid = getattr(entry, "id", "") or link or hashlib.sha256(text.encode()).hexdigest()
    published = getattr(entry, "published", "") or getattr(entry, "updated", "") or ""
    return {
        "uid": hashlib.sha256(uid.encode()).hexdigest(),
        "title": title[:300],
        "summary": re.sub(r"\s+", " ", summary).strip()[:1000],
        "link": link,
        "price": price,
        "currency": currency,
        "source": source_name,
        "published": published,
        "raw": text[:2000],
    }

def classify(item, categories):
    haystack = (item["title"] + " " + item["summary"]).lower()
    for category, rule in categories.items():
        keywords = [str(x).lower() for x in rule.get("keywords", [])]
        if keywords and any(k in haystack for k in keywords):
            return category, rule
    return None, None

def init_db(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS listings (
            uid TEXT PRIMARY KEY, title TEXT, link TEXT, price REAL,
            currency TEXT, source TEXT, category TEXT, reference_price REAL,
            discount REAL, first_seen TEXT, published TEXT, alerted INTEGER DEFAULT 0
        )
    """)
    conn.commit()

def send_telegram(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        logging.warning("Telegram not configured; printing alert instead.")
        print("\n" + message + "\n")
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    response = requests.post(url, json={
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
        "disable_web_page_preview": False,
    }, timeout=20)
    response.raise_for_status()
    return True

def format_alert(item, category, reference, discount):
    price = f'{item["price"]:.2f} {item["currency"]}' if item["price"] is not None else "cena nezistená"
    ref = f'{reference:.2f} {item["currency"]}' if reference is not None else "bez referenčnej ceny"
    return (
        f"💎 MOŽNÝ DEAL – {discount:.0f}% pod referenciou\n\n"
        f"{item['title']}\n"
        f"Kategória: {category}\n"
        f"Cena v inzeráte: {price}\n"
        f"Referenčná cena: {ref}\n"
        f"Zdroj: {item['source']}\n"
        f"Poznámka: automatický odhad, stav a pravosť treba overiť.\n"
        f"{item['link']}"
    )

def main():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f) or {}
    categories = config.get("categories", {})
    feeds = config.get("feeds") or []
    conn = sqlite3.connect(DB_PATH)
    init_db(conn)
    candidates = []

    for feed_cfg in feeds:
        feed_url = feed_cfg.get("url", "").strip()
        if not feed_url:
            continue
        name = feed_cfg.get("name") or urlparse(feed_url).netloc
        try:
            parsed = feedparser.parse(feed_url)
            if parsed.bozo and not parsed.entries:
                logging.warning("Feed error %s: %s", name, parsed.bozo_exception)
                continue
            for entry in parsed.entries:
                item = normalize_item(entry, name)
                if not item["title"] or not item["link"]:
                    continue
                category, rule = classify(item, categories)
                reference = None
                discount = None
                if rule and item["price"] is not None:
                    currency = item["currency"]
                    reference = (rule.get("reference_price", {}) or {}).get(currency)
                    if reference and reference > 0 and item["price"] > 0:
                        discount = (1 - item["price"] / float(reference)) * 100
                exists = conn.execute("SELECT 1 FROM listings WHERE uid=?", (item["uid"],)).fetchone()
                if exists:
                    continue
                conn.execute("""
                    INSERT INTO listings(uid,title,link,price,currency,source,category,reference_price,discount,first_seen,published)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?)
                """, (
                    item["uid"], item["title"], item["link"], item["price"], item["currency"],
                    item["source"], category, reference, discount,
                    datetime.now(timezone.utc).isoformat(), item["published"]
                ))
                if discount is not None and discount >= MIN_DISCOUNT:
                    candidates.append((item, category, reference, discount))
            conn.commit()
        except Exception as exc:
            logging.exception("Could not read feed %s: %s", name, exc)

    candidates.sort(key=lambda x: x[3], reverse=True)
    sent = 0
    for item, category, reference, discount in candidates:
        if sent >= MAX_ALERTS:
            break
        try:
            send_telegram(format_alert(item, category, reference, discount))
            conn.execute("UPDATE listings SET alerted=1 WHERE uid=?", (item["uid"],))
            conn.commit()
            sent += 1
        except Exception:
            logging.exception("Telegram alert failed for %s", item["link"])
    logging.info("Done. New qualifying offers: %d; alerts sent: %d", len(candidates), sent)
    conn.close()

if __name__ == "__main__":
    main()
