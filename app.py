import os, re, sqlite3, hashlib, logging
from datetime import datetime, timezone
from urllib.parse import urlparse
import feedparser, requests, yaml

DB = "deals.sqlite3"
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

def parse_price(text):
    if not text:
        return None, None
    s = str(text).replace("\xa0", " ")
    patterns = [
        (r"(\d[\d\s.,]*)\s*(€|eur)\b", "EUR"),
        (r"(€|eur)\s*(\d[\d\s.,]*)", "EUR"),
        (r"(\d[\d\s.,]*)\s*(kč|czk)\b", "CZK"),
        (r"(kč|czk)\s*(\d[\d\s.,]*)", "CZK"),
    ]
    for pat, cur in patterns:
        m = re.search(pat, s, re.I)
        if m:
            raw = m.group(1) if m.lastindex == 1 else m.group(2)
            raw = re.sub(r"\s", "", raw)
            # Treat a single comma/dot followed by 1-2 digits as decimals; otherwise thousands.
            if re.search(r"[,.]\d{1,2}$", raw):
                raw = raw.replace(".", "").replace(",", ".")
            else:
                raw = raw.replace(".", "").replace(",", "")
            try:
                return float(raw), cur
            except ValueError:
                pass
    return None, None

def load_config():
    with open("config.yml", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    cfg["feeds"] = cfg.get("feeds") or []
    cfg["categories"] = cfg.get("categories") or {}
    cfg["reference_prices_eur"] = cfg.get("reference_prices_eur") or {}
    return cfg

def eur_amount(price, currency, rate):
    if price is None: return None
    return price if currency == "EUR" else price / rate if currency == "CZK" else None

def category_for(text, categories):
    low = text.lower()
    for category, words in categories.items():
        if any(str(w).lower() in low for w in (words or [])):
            return category
    return "other"

def score_deal(price_eur, reference, title):
    if not price_eur or not reference or reference <= 0:
        return 0, None
    discount = (reference - price_eur) / reference * 100
    # Conservative confidence penalty for generic titles / ambiguous listing.
    confidence = 1.0 if len(title.split()) >= 3 else 0.75
    score = max(0, min(100, round(discount * confidence)))
    return score, discount

def telegram_send(text):
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        logging.warning("Telegram secrets are not configured; skipping message.")
        return False
    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data={"chat_id": chat_id, "text": text, "disable_web_page_preview": False},
        timeout=20,
    )
    r.raise_for_status()
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram API error: {data}")
    return True

def ensure_db(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS seen (
        listing_id TEXT PRIMARY KEY, title TEXT, url TEXT, price REAL,
        currency TEXT, first_seen TEXT, score INTEGER
    )""")
    conn.commit()

def main():
    cfg = load_config()
    feeds = cfg["feeds"]
    if not feeds:
        logging.warning("No feeds configured. Add permitted RSS/Atom URLs to config.yml.")
        logging.info("Configuration and Telegram credentials loaded; no listings scanned.")
        return
    rate = float(cfg.get("czk_per_eur", 25.0))
    min_score = int(cfg.get("min_deal_score", 55))
    max_alerts = int(os.getenv("MAX_ALERTS_PER_RUN", cfg.get("max_alerts_per_run", 10)))
    refs = cfg["reference_prices_eur"]
    categories = cfg["categories"]
    conn = sqlite3.connect(DB)
    ensure_db(conn)
    alerts = 0
    for feed_cfg in feeds:
        if isinstance(feed_cfg, str):
            feed_url, source = feed_cfg, urlparse(feed_cfg).netloc
        else:
            feed_url = feed_cfg.get("url")
            source = feed_cfg.get("name") or urlparse(feed_url or "").netloc
        if not feed_url:
            continue
        logging.info("Reading feed: %s (%s)", source, feed_url)
        parsed = feedparser.parse(feed_url)
        if parsed.bozo and not parsed.entries:
            logging.warning("Feed could not be parsed: %s", source)
            continue
        for entry in parsed.entries:
            title = entry.get("title", "Untitled").strip()
            summary = re.sub(r"<[^>]+>", " ", entry.get("summary", ""))
            url = entry.get("link", "")
            content = f"{title} {summary}"
            price, currency = parse_price(content)
            if price is None:
                continue
            category = category_for(content, categories)
            price_eur = eur_amount(price, currency, rate)
            reference = refs.get(category)
            score, discount = score_deal(price_eur, reference, title)
            identity = entry.get("id") or url or f"{title}|{price}|{source}"
            listing_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()
            try:
                conn.execute("INSERT INTO seen VALUES (?,?,?,?,?,?,?)",
                    (listing_id, title, url, price, currency, datetime.now(timezone.utc).isoformat(), score))
                conn.commit()
            except sqlite3.IntegrityError:
                continue
            if score >= min_score and alerts < max_alerts:
                msg = (f"🔥 DEAL HUNTER — {score}/100\n{title}\n"
                       f"Cena: {price:g} {currency}\n"
                       f"Referenčná cena (orientačná): €{reference:.0f}\n"
                       f"Odhadovaná zľava: {discount:.0f}%\n"
                       f"Zdroj: {source}\n{url}\n\n"
                       "Pozor: cenu a stav si over u predajcu; odhad nie je garantovaná trhová hodnota.")
                telegram_send(msg)
                alerts += 1
    conn.close()
    logging.info("Finished. New alerts sent: %d", alerts)

if __name__ == "__main__":
    main()
