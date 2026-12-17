from __future__ import annotations

import hashlib
import html
import logging
import os
import re
import sqlite3
import statistics
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from typing import Any
from urllib.parse import urlparse

import feedparser
import requests
import yaml
from shop_watch import ensure_shop_schema, process_shop_pages

DB_PATH = os.getenv("DEAL_HUNTER_DB", "deals.sqlite3")
USER_AGENT = "DealHunter/3.0 (RSS reader; contact: repository owner)"
LOG = logging.getLogger("deal_hunter")

STOPWORDS = {
    "predam", "predám", "predaj", "predavam", "predávam", "kupim", "kúpim",
    "ponukam", "ponúkam", "ponuka", "lacno", "dohoda", "dohodou", "cena",
    "stav", "super", "top", "novy", "nový", "nova", "nová", "nove", "nové",
    "pouzity", "použitý", "pouzita", "použitá", "funkcny", "funkčný",
    "funkcna", "funkčná", "original", "originál", "zachovaly", "zachovalý",
    "bez", "s", "na", "do", "od", "a", "the", "for", "with", "and",
    "osobne", "osobně", "poslem", "pošlem", "poslat", "poslat", "zaslem",
    "zaslem", "doprava", "dohoda", "vymena", "výměna", "交換",
}
BAD_CONDITION_TERMS = {
    "nefunkcny", "nefunkčný", "nefunkcna", "nefunkčná", "pokazeny", "pokazený",
    "pokazena", "pokazená", "poskodeny", "poškodený", "poskodene", "poškozené",
    "na-diely", "na-díly", "na-opravu", "na-opravu", "defekt", "broken",
}
GOOD_CONDITION_TERMS = {
    "nepouzity", "nepoužitý", "nepouzita", "nepoužitá", "zabaleny", "zabalený",
    "nerozbaleny", "nerozbalený", "novy", "nový", "new", "sealed",
}

def clean_html(value: str) -> str:
    value = html.unescape(str(value or ""))
    value = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", value)
    value = re.sub(r"(?s)<[^>]+>", " ", value)
    return re.sub(r"\s+", " ", value).strip()

def parse_number(raw: str) -> float | None:
    raw = re.sub(r"[^0-9,.\-]", "", raw or "")
    if not raw:
        return None
    if "," in raw and "." in raw:
        # Last separator is assumed to be the decimal separator.
        if raw.rfind(",") > raw.rfind("."):
            raw = raw.replace(".", "").replace(",", ".")
        else:
            raw = raw.replace(",", "")
    elif "," in raw or "." in raw:
        sep = "," if "," in raw else "."
        tail = raw.rsplit(sep, 1)[-1]
        if len(tail) == 3:
            raw = raw.replace(sep, "")
        else:
            raw = raw.replace(sep, ".")
    try:
        value = float(raw)
        return value if value > 0 else None
    except ValueError:
        return None

def parse_price(text: str, default_currency: str | None = None) -> tuple[float | None, str | None]:
    """Read explicit EUR/CZK price, or trailing ': 80' using feed's configured currency."""
    s = str(text or "").replace("\xa0", " ")
    patterns = [
        (r"(\d[\d\s.,]*)\s*(?:€|eur\b)", "EUR", 1),
        (r"(?:€|eur)\s*(\d[\d\s.,]*)", "EUR", 1),
        (r"(\d[\d\s.,]*)\s*(?:kč|kc|czk)\b", "CZK", 1),
        (r"(?:kč|kc|czk)\s*(\d[\d\s.,]*)", "CZK", 1),
    ]
    for pattern, currency, group in patterns:
        match = re.search(pattern, s, re.IGNORECASE)
        if match:
            return parse_number(match.group(group)), currency

    if default_currency in {"EUR", "CZK"}:
        match = re.search(r":\s*(\d[\d\s.,]*)\s*$", s)
        if match:
            return parse_number(match.group(1)), default_currency
    return None, None

def normalize_text(value: str) -> str:
    value = unicodedata.normalize("NFKD", value.lower())
    return "".join(ch for ch in value if not unicodedata.combining(ch))

def tokenize_product(title: str) -> list[str]:
    normalized = normalize_text(title)
    tokens = re.findall(r"[a-z0-9]+", normalized)
    out = []
    for token in tokens:
        if token in STOPWORDS or len(token) < 2:
            continue
        if token not in out:
            out.append(token)
    return out[:30]

def classify(text: str, category_config: dict[str, list[str]]) -> str:
    normalized = normalize_text(text)
    for category, keywords in category_config.items():
        if category == "other":
            continue
        for word in keywords or []:
            if normalize_text(str(word)) in normalized:
                return category
    return "other"

def similarity(tokens_a: list[str], tokens_b: list[str]) -> float:
    a, b = set(tokens_a), set(tokens_b)
    if not a or not b:
        return 0.0
    jaccard = len(a & b) / len(a | b)
    sequence = SequenceMatcher(None, " ".join(sorted(a)), " ".join(sorted(b))).ratio()
    # Jaccard is the primary signal; sequence adds tolerance for minor title variation.
    return round(max(jaccard, sequence * 0.72), 3)

def to_eur(price: float | None, currency: str | None, czk_per_eur: float) -> float | None:
    if price is None:
        return None
    if currency == "EUR":
        return price
    if currency == "CZK" and czk_per_eur > 0:
        return price / czk_per_eur
    return None

def load_config(path: str = "config.yml") -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as file:
        config = yaml.safe_load(file) or {}
    config["feeds"] = config.get("feeds") or []
    config["categories"] = config.get("categories") or {}
    config["settings"] = config.get("settings") or {}
    return config

def ensure_database(connection: sqlite3.Connection, config: dict[str, Any] | None = None) -> None:
    """
    Create the current schema and safely migrate older Deal Hunter databases.
    Existing rows are retained; missing columns are added in place before indexes
    or queries reference them.
    """
    connection.execute("""
        CREATE TABLE IF NOT EXISTS listings (
            listing_id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            description TEXT,
            source TEXT,
            url TEXT,
            price REAL,
            currency TEXT,
            price_eur REAL,
            category TEXT,
            tokens TEXT,
            published_at TEXT,
            seen_at TEXT NOT NULL,
            alerted_at TEXT
        )
    """)

    # Old releases may already have a `listings` table with a smaller column set.
    # SQLite's CREATE TABLE IF NOT EXISTS does not change that existing schema.
    existing = {
        row[1] for row in connection.execute("PRAGMA table_info(listings)").fetchall()
    }
    required_columns = {
        "listing_id": "TEXT",
        "title": "TEXT",
        "description": "TEXT",
        "source": "TEXT",
        "url": "TEXT",
        "price": "REAL",
        "currency": "TEXT",
        "price_eur": "REAL",
        "category": "TEXT",
        "tokens": "TEXT",
        "published_at": "TEXT",
        "seen_at": "TEXT",
        "alerted_at": "TEXT",
    }
    for column, sql_type in required_columns.items():
        if column not in existing:
            connection.execute(f"ALTER TABLE listings ADD COLUMN {column} {sql_type}")

    # Preserve useful legacy fields, where present, and assign stable IDs to rows
    # that were created by older releases.
    columns = {
        row[1] for row in connection.execute("PRAGMA table_info(listings)").fetchall()
    }
    now = datetime.now(timezone.utc).isoformat()

    if "name" in columns:
        connection.execute(
            "UPDATE listings SET title = COALESCE(NULLIF(title, ''), name)"
        )
    if "id" in columns:
        connection.execute(
            "UPDATE listings SET listing_id = COALESCE(NULLIF(listing_id, ''), CAST(id AS TEXT))"
        )
    if "guid" in columns:
        connection.execute(
            "UPDATE listings SET listing_id = COALESCE(NULLIF(listing_id, ''), CAST(guid AS TEXT))"
        )
    if "first_seen" in columns:
        connection.execute(
            "UPDATE listings SET seen_at = COALESCE(NULLIF(seen_at, ''), first_seen)"
        )
    if "created_at" in columns:
        connection.execute(
            "UPDATE listings SET seen_at = COALESCE(NULLIF(seen_at, ''), created_at)"
        )

    connection.execute(
        "UPDATE listings SET title = COALESCE(NULLIF(title, ''), 'Legacy listing')"
    )
    connection.execute(
        "UPDATE listings SET seen_at = COALESCE(NULLIF(seen_at, ''), ?)",
        (now,),
    )
    connection.execute(
        "UPDATE listings SET source = COALESCE(NULLIF(source, ''), 'Legacy database')"
    )
    connection.execute(
        "UPDATE listings SET category = COALESCE(NULLIF(category, ''), 'other')"
    )
    connection.execute(
        "UPDATE listings SET tokens = COALESCE(NULLIF(tokens, ''), '[]')"
    )

    # Fill EUR-normalised values for old rows where the stored currency is known.
    settings = (config or {}).get("settings", {})
    czk_rate = float(settings.get("czk_per_eur", 25.0))
    connection.execute(
        "UPDATE listings SET price_eur = price "
        "WHERE price_eur IS NULL AND price IS NOT NULL AND UPPER(currency) = 'EUR'"
    )
    if czk_rate > 0:
        connection.execute(
            "UPDATE listings SET price_eur = price / ? "
            "WHERE price_eur IS NULL AND price IS NOT NULL AND UPPER(currency) = 'CZK'",
            (czk_rate,),
        )

    # Some earlier tables lack a primary/unique key for listing_id. Repair blanks
    # and duplicates before adding a unique index.
    rows = connection.execute(
        "SELECT rowid, listing_id, url, title FROM listings ORDER BY rowid"
    ).fetchall()
    used_ids: set[str] = set()
    for rowid, current_id, url, title in rows:
        candidate = str(current_id or "").strip()
        if not candidate or candidate in used_ids:
            identity = str(url or title or f"legacy-row-{rowid}")
            candidate = "legacy-" + hashlib.sha256(
                f"{rowid}|{identity}".encode("utf-8")
            ).hexdigest()
            while candidate in used_ids:
                candidate += "x"
            connection.execute(
                "UPDATE listings SET listing_id = ? WHERE rowid = ?",
                (candidate, rowid),
            )
        used_ids.add(candidate)

    # Existing rows may have `tokens` as NULL or malformed; rebuild title tokens
    # for old records. Existing valid tokens remain intact.
    rows = connection.execute(
        "SELECT rowid, title, tokens FROM listings"
    ).fetchall()
    for rowid, title, tokens in rows:
        try:
            parsed_tokens = __import__("json").loads(tokens or "[]")
            if not isinstance(parsed_tokens, list):
                raise ValueError("tokens are not a list")
        except Exception:
            parsed_tokens = []
        if not parsed_tokens:
            connection.execute(
                "UPDATE listings SET tokens = ? WHERE rowid = ?",
                (json_dumps(tokenize_product(title or "")), rowid),
            )

    connection.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_listings_listing_id ON listings(listing_id)"
    )
    connection.execute("CREATE INDEX IF NOT EXISTS idx_listings_category ON listings(category)")
    connection.execute("CREATE INDEX IF NOT EXISTS idx_listings_price ON listings(price_eur)")
    ensure_shop_schema(connection)
    connection.commit()

def make_listing_id(entry: dict[str, Any], url: str, title: str) -> str:
    identity = str(entry.get("id") or entry.get("guid") or url or title)
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()

def extract_listing(entry: dict[str, Any], feed_cfg: dict[str, Any], config: dict[str, Any]) -> dict[str, Any] | None:
    title = clean_html(entry.get("title", "")).strip()
    description = clean_html(entry.get("summary", ""))
    if not description and entry.get("description"):
        description = clean_html(entry.get("description", ""))
    url = str(entry.get("link") or entry.get("id") or "")
    source = str(feed_cfg.get("name") or urlparse(url).netloc or "RSS")
    default_currency = feed_cfg.get("default_currency")

    # Explicit price+currency can occur in either title or description.
    price, currency = parse_price(title, None)
    if price is None:
        price, currency = parse_price(description, None)
    # Bazoš commonly puts a bare amount after the last colon in the title.
    if price is None:
        price, currency = parse_price(title, default_currency)
    if price is None:
        return None

    czk_rate = float(config["settings"].get("czk_per_eur", 25.0))
    price_eur = to_eur(price, currency, czk_rate)
    if not title:
        title = "Inzerát bez názvu"
    category = classify(f"{title} {description}", config["categories"])
    tokens = tokenize_product(title)
    listing_id = make_listing_id(entry, url, title)
    published = entry.get("published") or entry.get("updated") or ""
    return {
        "listing_id": listing_id, "title": title, "description": description[:1500],
        "source": source, "url": url, "price": price, "currency": currency,
        "price_eur": price_eur, "category": category, "tokens": tokens,
        "published_at": published,
    }

def fetch_feed(feed_cfg: dict[str, Any]) -> tuple[list[dict[str, Any]], str | None]:
    url = feed_cfg.get("url")
    if not url:
        return [], "missing URL"
    try:
        response = requests.get(url, timeout=30, headers={"User-Agent": USER_AGENT})
        response.raise_for_status()
        parsed = feedparser.parse(response.content)
        if parsed.bozo and not parsed.entries:
            return [], f"RSS parse error: {parsed.bozo_exception}"
        return list(parsed.entries), None
    except requests.RequestException as error:
        return [], f"HTTP error: {error}"

def save_or_update(connection: sqlite3.Connection, listing: dict[str, Any]) -> bool:
    cursor = connection.execute("""
        INSERT OR IGNORE INTO listings
        (listing_id, title, description, source, url, price, currency, price_eur,
         category, tokens, published_at, seen_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        listing["listing_id"], listing["title"], listing["description"], listing["source"],
        listing["url"], listing["price"], listing["currency"], listing["price_eur"],
        listing["category"], json_dumps(listing["tokens"]), listing["published_at"],
        datetime.now(timezone.utc).isoformat(),
    ))
    connection.commit()
    return cursor.rowcount > 0

def json_dumps(value: Any) -> str:
    import json
    return json.dumps(value, ensure_ascii=False)

def find_comparables(connection: sqlite3.Connection, listing: dict[str, Any],
                     days: int, min_similarity: float, limit: int = 150) -> list[dict[str, Any]]:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    rows = connection.execute("""
        SELECT listing_id, title, price_eur, tokens, source
        FROM listings
        WHERE category = ? AND price_eur IS NOT NULL AND seen_at >= ?
          AND listing_id != ?
        ORDER BY seen_at DESC LIMIT ?
    """, (listing["category"], cutoff, listing["listing_id"], limit)).fetchall()

    comparable = []
    for row in rows:
        try:
            other_tokens = __import__("json").loads(row[3] or "[]")
        except Exception:
            other_tokens = []
        sim = similarity(listing["tokens"], other_tokens)
        if sim >= min_similarity and len(set(listing["tokens"]) & set(other_tokens)) >= 2:
            comparable.append({
                "title": row[1], "price_eur": float(row[2]), "similarity": sim, "source": row[4]
            })
    return comparable

def condition_multiplier(text: str) -> float:
    normalized = normalize_text(text)
    tokens = set(re.findall(r"[a-z0-9]+", normalized))
    if any(normalize_text(term) in normalized for term in BAD_CONDITION_TERMS):
        return 0.55
    if any(normalize_text(term) in normalized for term in GOOD_CONDITION_TERMS):
        return 1.0
    return 0.88  # Missing condition details reduce confidence conservatively.

def evaluate_listing(connection: sqlite3.Connection, listing: dict[str, Any],
                     settings: dict[str, Any]) -> dict[str, Any] | None:
    if listing["price_eur"] is None or listing["category"] == "other":
        return None
    comparables = find_comparables(
        connection, listing,
        int(settings.get("comparison_window_days", 90)),
        float(settings.get("min_title_similarity", 0.42)),
    )
    minimum = int(settings.get("minimum_comparables", 3))
    if len(comparables) < minimum:
        return None

    # Trim extreme asks around the median to reduce accidental outliers.
    prices = [item["price_eur"] for item in comparables]
    median = statistics.median(prices)
    if median <= 0:
        return None
    discount = (median - listing["price_eur"]) / median * 100
    avg_similarity = statistics.mean(item["similarity"] for item in comparables)
    sample_confidence = min(1.0, len(comparables) / 8.0)
    condition_factor = condition_multiplier(f"{listing['title']} {listing['description']}")
    confidence = min(0.99, sample_confidence * avg_similarity * condition_factor)
    score = max(0, min(100, round(max(0, discount) * confidence * 1.7)))
    return {
        "median_eur": median, "discount_percent": discount, "score": score,
        "confidence": confidence, "count": len(comparables),
        "comparables": comparables[:5],
    }

def telegram_send(message: str) -> bool:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        LOG.warning("Telegram secrets are missing; alert not sent.")
        return False
    response = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data={"chat_id": chat_id, "text": message, "disable_web_page_preview": False},
        timeout=20,
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram API returned an unsuccessful response: {payload}")
    return True

def alert_message(listing: dict[str, Any], evaluation: dict[str, Any]) -> str:
    confidence = evaluation["confidence"]
    if confidence >= 0.70:
        confidence_label = "vyššia"
    elif confidence >= 0.45:
        confidence_label = "stredná"
    else:
        confidence_label = "nižšia"
    price = f'{listing["price"]:g} {listing["currency"] or ""}'.strip()
    examples = "\n".join(
        f'• €{item["price_eur"]:.0f} — {item["title"][:90]}'
        for item in evaluation["comparables"][:3]
    )
    return (
        f'🔥 DEAL HUNTER — skóre {evaluation["score"]}/100\n'
        f'{listing["title"]}\n'
        f'Cena: {price}\n'
        f'Medián podobných aktívnych inzerátov: €{evaluation["median_eur"]:.0f}\n'
        f'Rozdiel oproti mediánu: {evaluation["discount_percent"]:.0f}%\n'
        f'Porovnateľné ponuky: {evaluation["count"]}\n'
        f'Spoľahlivosť odhadu: {confidence_label}\n'
        f'Zdroj: {listing["source"]}\n'
        f'{listing["url"]}\n\n'
        f'Príklady porovnaní:\n{examples}\n\n'
        'Poznámka: ide o porovnanie s cenami aktívnych inzerátov, nie potvrdenými predajnými cenami. '
        'Skontroluj presný model, stav a podmienky pred kúpou.'
    )

def run(config_path: str = "config.yml") -> int:
    config = load_config(config_path)
    feeds = [f for f in config["feeds"] if f.get("enabled", True)]
    settings = config["settings"]
    connection = sqlite3.connect(DB_PATH)
    ensure_database(connection, config)
    total_new, scanned, alerts = 0, 0, 0
    feed_failures = []

    for feed_cfg in feeds:
        entries, error = fetch_feed(feed_cfg)
        if error:
            feed_failures.append(f'{feed_cfg.get("name", "RSS")}: {error}')
            LOG.warning("%s", feed_failures[-1])
            continue
        LOG.info("Feed %s: %d entries", feed_cfg.get("name"), len(entries))
        for entry in entries:
            listing = extract_listing(entry, feed_cfg, config)
            if not listing:
                continue
            scanned += 1
            if save_or_update(connection, listing):
                total_new += 1

    # Re-evaluate recent unalerted entries on every run. This allows old listings
    # to qualify later when enough comparable offers have accumulated in the DB.
    cutoff = (datetime.now(timezone.utc) - timedelta(days=int(settings.get("alert_listing_age_days", 21)))).isoformat()
    pending = connection.execute("""
        SELECT listing_id, title, description, source, url, price, currency,
               price_eur, category, tokens, published_at
        FROM listings WHERE alerted_at IS NULL AND price_eur IS NOT NULL
          AND category != 'other' AND seen_at >= ?
        ORDER BY seen_at DESC LIMIT 500
    """, (cutoff,)).fetchall()

    for row in pending:
        import json
        listing = {
            "listing_id": row[0], "title": row[1], "description": row[2] or "",
            "source": row[3] or "RSS", "url": row[4] or "", "price": row[5],
            "currency": row[6], "price_eur": row[7], "category": row[8],
            "tokens": json.loads(row[9] or "[]"), "published_at": row[10] or "",
        }
        evaluation = evaluate_listing(connection, listing, settings)
        if not evaluation:
            continue
        if evaluation["discount_percent"] < float(settings.get("minimum_discount_percent", 25)):
            continue
        if evaluation["score"] < int(settings.get("minimum_deal_score", 60)):
            continue
        if alerts >= int(settings.get("max_alerts_per_run", 5)):
            break
        if telegram_send(alert_message(listing, evaluation)):
            connection.execute(
                "UPDATE listings SET alerted_at = ? WHERE listing_id = ?",
                (datetime.now(timezone.utc).isoformat(), listing["listing_id"]),
            )
            connection.commit()
            alerts += 1

    shop_stats = {"pages": 0, "offers": 0, "alerts": 0, "errors": 0}
    try:
        shop_stats = process_shop_pages(config, connection, telegram_send)
    except Exception:
        LOG.exception("Shop page monitoring failed; RSS monitoring completed independently.")

    connection.close()
    LOG.info(
        "Run summary: RSS listings=%d, newly stored=%d, resale alerts=%d; "
        "shop pages=%d, shop offers parsed=%d, shop alerts=%d, shop errors=%d",
        scanned, total_new, alerts, shop_stats.get("pages", 0),
        shop_stats.get("offers", 0), shop_stats.get("alerts", 0),
        shop_stats.get("errors", 0)
    )
    if not feeds:
        LOG.warning("No enabled RSS feeds are configured.")
    if feed_failures:
        LOG.warning("Feed failures: %d", len(feed_failures))
    return 0

if __name__ == "__main__":
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(message)s")
    run()
