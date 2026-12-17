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
from vision import analyze_image, extract_image_url
from product_identity import product_key_from_title

DB_PATH = os.getenv("DEAL_HUNTER_DB", "deals.sqlite3")
USER_AGENT = "DealHunter/4.1 (public RSS reader; contact: repository owner)"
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
    "crack", "cracked", "damaged",
}
MINOR_VISUAL_TERMS = {"scratch", "scratched", "dent", "dented", "scuff", "scuffed", "worn"}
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

def model_key_from_text(value: str) -> str:
    """Canonical product/variant key shared with retailer offer parsing."""
    return product_key_from_title(value)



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
            alerted_at TEXT,
            photo_url TEXT,
            model_key TEXT,
            vision_item_type TEXT,
            vision_brand_model TEXT,
            vision_identification_basis TEXT,
            vision_title_consistency TEXT,
            vision_condition TEXT,
            vision_damage TEXT,
            vision_accessories TEXT,
            vision_notes TEXT,
            vision_confidence TEXT,
            vision_model TEXT,
            vision_attempted_model TEXT,
            vision_analyzed_at TEXT,
            vision_attempts INTEGER DEFAULT 0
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
        "photo_url": "TEXT",
        "model_key": "TEXT",
        "vision_item_type": "TEXT",
        "vision_brand_model": "TEXT",
        "vision_identification_basis": "TEXT",
        "vision_title_consistency": "TEXT",
        "vision_condition": "TEXT",
        "vision_damage": "TEXT",
        "vision_accessories": "TEXT",
        "vision_notes": "TEXT",
        "vision_confidence": "TEXT",
        "vision_model": "TEXT",
        "vision_attempted_model": "TEXT",
        "vision_analyzed_at": "TEXT",
        "vision_attempts": "INTEGER DEFAULT 0",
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
    connection.execute("""
        CREATE TABLE IF NOT EXISTS price_history (
            history_id INTEGER PRIMARY KEY AUTOINCREMENT,
            listing_id TEXT NOT NULL,
            product_key TEXT,
            title TEXT NOT NULL,
            source TEXT,
            price REAL,
            currency TEXT,
            price_eur REAL,
            category TEXT,
            observed_at TEXT NOT NULL
        )
    """)
    price_history_columns = {
        row[1] for row in connection.execute("PRAGMA table_info(price_history)").fetchall()
    }
    if "category" not in price_history_columns:
        connection.execute("ALTER TABLE price_history ADD COLUMN category TEXT")
    connection.execute("CREATE INDEX IF NOT EXISTS idx_price_history_product ON price_history(product_key, observed_at)")
    connection.execute("CREATE INDEX IF NOT EXISTS idx_price_history_listing ON price_history(listing_id, observed_at)")
    connection.execute("""
        CREATE TABLE IF NOT EXISTS product_catalog (
            product_key TEXT PRIMARY KEY,
            category TEXT,
            representative_title TEXT,
            sample_count INTEGER NOT NULL,
            median_price_eur REAL NOT NULL,
            min_price_eur REAL NOT NULL,
            max_price_eur REAL NOT NULL,
            last_seen TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    connection.execute("CREATE INDEX IF NOT EXISTS idx_product_catalog_category ON product_catalog(category, sample_count)")

    # Re-normalize product keys created by older versions using the current shared identity rules.
    canonical_rows = connection.execute("""
        SELECT listing_id, title, model_key, vision_brand_model,
               vision_identification_basis, vision_confidence
        FROM listings
    """).fetchall()
    for listing_id, title, current_key, vision_model, vision_basis, vision_confidence in canonical_rows:
        title_key = model_key_from_text(title or "")
        visual_key = ""
        if (
            vision_model and vision_model != "unknown"
            and vision_basis in {"visible_label", "visible_logo_and_design"}
            and vision_confidence in {"medium", "high"}
        ):
            visual_key = model_key_from_text(vision_model)
        canonical_key = visual_key or title_key or current_key
        if canonical_key and canonical_key != current_key:
            connection.execute(
                "UPDATE listings SET model_key=? WHERE listing_id=?",
                (canonical_key, listing_id),
            )
            connection.execute(
                "UPDATE price_history SET product_key=? WHERE listing_id=?",
                (canonical_key, listing_id),
            )

    # Backfill categories for history created by older releases.
    connection.execute("""
        UPDATE price_history
        SET category = (
            SELECT listings.category FROM listings
            WHERE listings.listing_id = price_history.listing_id
        )
        WHERE category IS NULL
    """)

    # Backfill normalized model keys and initial price observations from the existing database.
    legacy_rows = connection.execute(
        "SELECT listing_id, title, source, price, currency, price_eur, seen_at, model_key "
        "FROM listings WHERE price_eur IS NOT NULL"
    ).fetchall()
    for listing_id, title, source, price, currency, price_eur, seen_at, model_key in legacy_rows:
        key = model_key or model_key_from_text(title or "")
        if key and not model_key:
            connection.execute("UPDATE listings SET model_key=? WHERE listing_id=?", (key, listing_id))
        connection.execute(
            "INSERT INTO price_history (listing_id, product_key, title, source, price, currency, price_eur, category, observed_at) "
            "SELECT ?, ?, ?, ?, ?, ?, ?, ?, ? WHERE NOT EXISTS "
            "(SELECT 1 FROM price_history WHERE listing_id=?)",
            (listing_id, key, title or "Legacy listing", source or "Legacy database",
             price, currency, price_eur,
             connection.execute("SELECT category FROM listings WHERE listing_id=?", (listing_id,)).fetchone()[0],
             seen_at or now, listing_id),
        )
    ensure_shop_schema(connection)
    connection.commit()

def refresh_product_catalog(connection: sqlite3.Connection, settings: dict[str, Any]) -> int:
    """Aggregate the latest known asking prices per offer/model across all configured sources."""
    days = int(settings.get("catalog_window_days", 180))
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    rows = connection.execute("""
        SELECT h.listing_id, h.product_key, h.category, h.title, h.price_eur,
               h.source, h.observed_at
        FROM price_history h
        JOIN (
            SELECT listing_id, MAX(observed_at) AS latest_observation
            FROM price_history
            WHERE observed_at >= ? AND price_eur IS NOT NULL AND price_eur > 0
            GROUP BY listing_id
        ) latest
          ON latest.listing_id=h.listing_id
         AND latest.latest_observation=h.observed_at
        WHERE h.product_key IS NOT NULL AND h.product_key != ''
          AND h.price_eur IS NOT NULL AND h.price_eur > 0
          AND h.category IS NOT NULL AND h.category != 'other'
    """, (cutoff,)).fetchall()

    grouped: dict[str, list[tuple[str, str, float, str]]] = {}
    for listing_id, key, category, title, price, source, observed_at in rows:
        grouped.setdefault(key, []).append((category, title, float(price), observed_at or ""))

    now = datetime.now(timezone.utc).isoformat()
    min_samples = int(settings.get("catalog_min_samples", 2))
    updated = 0
    for key, items in grouped.items():
        prices = sorted(item[2] for item in items)
        if len(prices) < min_samples:
            continue
        latest = max(items, key=lambda item: item[3])
        connection.execute("""
            INSERT INTO product_catalog
            (product_key, category, representative_title, sample_count,
             median_price_eur, min_price_eur, max_price_eur, last_seen, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(product_key) DO UPDATE SET
              category=excluded.category,
              representative_title=excluded.representative_title,
              sample_count=excluded.sample_count,
              median_price_eur=excluded.median_price_eur,
              min_price_eur=excluded.min_price_eur,
              max_price_eur=excluded.max_price_eur,
              last_seen=excluded.last_seen,
              updated_at=excluded.updated_at
        """, (
            key, latest[0], latest[1], len(prices), float(statistics.median(prices)),
            min(prices), max(prices), latest[3], now,
        ))
        updated += 1

    active_keys = set(grouped)
    existing_keys = connection.execute("SELECT product_key FROM product_catalog").fetchall()
    for (key,) in existing_keys:
        if key not in active_keys or len(grouped.get(key, [])) < min_samples:
            connection.execute("DELETE FROM product_catalog WHERE product_key=?", (key,))
    connection.commit()
    LOG.info("Unified product price catalog refreshed: %d model groups", updated)
    return updated



def make_listing_id(entry: dict[str, Any], url: str, title: str) -> str:
    identity = str(entry.get("id") or entry.get("guid") or url or title)
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()

def extract_listing(entry: dict[str, Any], feed_cfg: dict[str, Any], config: dict[str, Any]) -> dict[str, Any] | None:
    title = clean_html(entry.get("title", "")).strip()
    raw_description = entry.get("summary", "") or entry.get("description", "")
    if not raw_description and entry.get("content"):
        content_items = entry.get("content") or []
        if content_items and isinstance(content_items[0], dict):
            raw_description = content_items[0].get("value", "")
    description = clean_html(raw_description)
    photo_url = extract_image_url(raw_description, entry.get("media_content"))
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
        "published_at": published, "photo_url": photo_url,
        "model_key": model_key_from_text(title),
    }

def fetch_feed(feed_cfg: dict[str, Any], attempts: int = 2) -> tuple[list[dict[str, Any]], str | None]:
    """Fetch an explicitly configured RSS feed with polite retry only for transient failures."""
    url = feed_cfg.get("url")
    if not url:
        return [], "missing URL"
    last_error = None
    for attempt in range(attempts + 1):
        try:
            response = requests.get(url, timeout=30, headers={"User-Agent": USER_AGENT})
            if response.status_code in (401, 403, 404, 410):
                response.raise_for_status()
            if response.status_code in (408, 425, 429, 500, 502, 503, 504):
                response.raise_for_status()
            response.raise_for_status()
            parsed = feedparser.parse(response.content)
            if parsed.bozo and not parsed.entries:
                return [], f"RSS parse error: {parsed.bozo_exception}"
            return list(parsed.entries), None
        except requests.HTTPError as error:
            status = error.response.status_code if error.response is not None else None
            if status not in (408, 425, 429, 500, 502, 503, 504) or attempt >= attempts:
                return [], f"HTTP error: {error}"
            last_error = error
        except requests.RequestException as error:
            if attempt >= attempts:
                return [], f"HTTP error: {error}"
            last_error = error
        delay = min(8, 2 ** (attempt + 1))
        LOG.warning("Temporary RSS fetch error for %s; retrying in %ds", url, delay)
        time.sleep(delay)
    return [], f"RSS fetch failed: {last_error}"


def save_or_update(connection: sqlite3.Connection, listing: dict[str, Any]) -> bool:
    now = datetime.now(timezone.utc).isoformat()
    existing = connection.execute(
        "SELECT price, currency, model_key FROM listings WHERE listing_id = ?",
        (listing["listing_id"],)
    ).fetchone()
    if existing is None:
        connection.execute("""
            INSERT OR IGNORE INTO listings
            (listing_id, title, description, source, url, price, currency, price_eur,
             category, tokens, published_at, seen_at, photo_url, model_key)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            listing["listing_id"], listing["title"], listing["description"], listing["source"],
            listing["url"], listing["price"], listing["currency"], listing["price_eur"],
            listing["category"], json_dumps(listing["tokens"]), listing["published_at"],
            now, listing.get("photo_url"), listing.get("model_key") or model_key_from_text(listing["title"]),
        ))
        _record_price_observation(connection, listing, now)
        connection.commit()
        return True

    old_price, old_currency, old_model_key = existing
    new_model_key = listing.get("model_key") or old_model_key or model_key_from_text(listing["title"])
    connection.execute("""
        UPDATE listings SET title=?, description=?, source=?, url=?,
          photo_url=COALESCE(photo_url, ?), model_key=COALESCE(model_key, ?)
        WHERE listing_id=?
    """, (
        listing["title"], listing["description"], listing["source"], listing["url"],
        listing.get("photo_url"), new_model_key, listing["listing_id"],
    ))
    if old_price != listing["price"] or old_currency != listing["currency"]:
        connection.execute(
            "UPDATE listings SET price=?, currency=?, price_eur=? WHERE listing_id=?",
            (listing["price"], listing["currency"], listing["price_eur"], listing["listing_id"]),
        )
        _record_price_observation(connection, listing, now)
    connection.commit()
    return False

def _record_price_observation(connection: sqlite3.Connection, listing: dict[str, Any], now: str):
    if listing.get("price_eur") is None:
        return
    connection.execute("""
        INSERT INTO price_history
        (listing_id, product_key, title, source, price, currency, price_eur, category, observed_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        listing["listing_id"], listing.get("model_key") or model_key_from_text(listing["title"]),
        listing["title"], listing["source"], listing["price"], listing["currency"],
        listing["price_eur"], listing.get("category", "other"), now,
    ))


def json_dumps(value: Any) -> str:
    import json
    return json.dumps(value, ensure_ascii=False)

def find_comparables(connection: sqlite3.Connection, listing: dict[str, Any],
                     days: int, min_similarity: float, limit: int = 300) -> list[dict[str, Any]]:
    """Compare with the latest known price per listing from all permitted sources."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    rows = connection.execute("""
        SELECT h.listing_id, h.title, h.price_eur, h.product_key, h.source, h.category
        FROM price_history h
        JOIN (
            SELECT listing_id, MAX(observed_at) AS latest_observation
            FROM price_history
            WHERE observed_at >= ? AND price_eur IS NOT NULL AND price_eur > 0
            GROUP BY listing_id
        ) latest
          ON latest.listing_id = h.listing_id
         AND latest.latest_observation = h.observed_at
        WHERE h.price_eur IS NOT NULL AND h.price_eur > 0
          AND (h.category = ? OR h.category IS NULL)
          AND h.listing_id != ?
        ORDER BY h.observed_at DESC LIMIT ?
    """, (cutoff, listing["category"], listing["listing_id"], limit)).fetchall()

    comparable = []
    listing_key = listing.get("model_key") or model_key_from_text(listing["title"])
    for row in rows:
        other_key = row[3] or ""
        exact_model = bool(listing_key) and listing_key == other_key
        other_tokens = tokenize_product(row[1] or "")
        sim = 0.98 if exact_model else similarity(listing["tokens"], other_tokens)
        shared = len(set(listing["tokens"]) & set(other_tokens))
        if exact_model or (sim >= min_similarity and shared >= 2):
            comparable.append({
                "title": row[1], "price_eur": float(row[2]), "similarity": sim,
                "source": row[4], "exact_model": exact_model,
            })
    return comparable


def condition_multiplier(text: str, vision_damage: str = '') -> float:
    normalized = normalize_text(text + ' ' + str(vision_damage or ''))
    tokens = set(re.findall(r"[a-z0-9]+", normalized))
    if any(normalize_text(term) in normalized for term in BAD_CONDITION_TERMS):
        return 0.55
    if any(normalize_text(term) in normalized for term in MINOR_VISUAL_TERMS):
        return 0.82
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
    trusted_visual_risk = ""
    if listing.get("vision_confidence") in {"medium", "high"}:
        trusted_visual_risk = " ".join([
            str(listing.get("vision_condition") or ""),
            str(listing.get("vision_damage") or ""),
        ])
    condition_factor = condition_multiplier(
        f"{listing['title']} {listing['description']}", trusted_visual_risk
    )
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
        f'{listing["url"]}\n'
        + (f'Fotografia: {listing["photo_url"]}\n' if listing.get("photo_url") else '')
        + (f'AI identifikácia: {listing.get("vision_brand_model")} ({listing.get("vision_identification_basis")})\n' if listing.get("vision_brand_model") and listing.get("vision_brand_model") != "unknown" else '')
        + (f'Zhoda názvu a fotografie: {listing.get("vision_title_consistency")}\n' if listing.get("vision_title_consistency") else '')
        + (f'AI viditeľný stav: {listing.get("vision_condition")}\n' if listing.get("vision_condition") else '')
        + (f'AI viditeľné poškodenie: {listing.get("vision_damage")}\n' if listing.get("vision_damage") and listing.get("vision_damage") != "[]" else '')
        + (f'AI príslušenstvo: {listing.get("vision_accessories")}\n' if listing.get("vision_accessories") and listing.get("vision_accessories") != "[]" else '')
        + (f'AI istota obrazu: {listing.get("vision_confidence")}\n' if listing.get("vision_confidence") else '')
        + f'\nPríklady porovnaní:\n{examples}\n\n'
        'Poznámka: ide o porovnanie s cenami aktívnych inzerátov, nie potvrdenými predajnými cenami. '
        'Skontroluj presný model, stav a podmienky pred kúpou.'
    )

def process_pending_vision(connection: sqlite3.Connection, settings: dict[str, Any]) -> dict[str, int]:
    stats = {"analysed": 0, "failed": 0, "fallback_used": 0}
    if not settings.get("vision_enabled", True):
        LOG.info("Vision analysis disabled by config.")
        return stats

    ollama_url = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434")
    primary_model = os.getenv("VISION_MODEL", "qwen3.5:4b")
    fallback_model = str(settings.get("vision_fallback_model", "qwen3.5:2b"))
    try:
        tags_response = requests.get(ollama_url.rstrip("/") + "/api/tags", timeout=5)
        tags_response.raise_for_status()
        available_models = [item.get("name", "") for item in tags_response.json().get("models", [])]
    except Exception as error:
        LOG.warning("Local vision service is unavailable; skipping image queue: %s", error)
        return stats

    model_order = [model for model in (primary_model, fallback_model) if model in available_models]
    if not model_order:
        LOG.warning("No configured vision model is loaded. Expected %s or %s.", primary_model, fallback_model)
        return stats

    max_images = int(settings.get("max_vision_analyses_per_run", 2))
    max_total_attempts = int(settings.get("vision_max_attempts_per_listing", 4))
    allowed_hosts = settings.get("allowed_image_hosts") or ["bazos.sk", "bazos.cz"]

    rows = connection.execute("""
        SELECT listing_id, title, description, photo_url, category, vision_model,
               vision_attempted_model, COALESCE(vision_attempts, 0)
        FROM listings
        WHERE photo_url IS NOT NULL AND price_eur IS NOT NULL
          AND COALESCE(vision_model, '') NOT IN (?, ?)
        ORDER BY seen_at DESC LIMIT ?
    """, (primary_model, fallback_model, max_images * 10)).fetchall()

    candidates = [row for row in rows if int(row[7] or 0) < max_total_attempts][:max_images]
    if not candidates:
        LOG.info("Vision queue: no new priced listings with photos for configured models.")
        return stats

    LOG.info("Vision queue: %d candidate photos; available models=%s", len(candidates), ", ".join(model_order))
    for listing_id, title, description, photo_url, old_category, old_model, attempted_model, attempts in candidates:
        succeeded = False
        # Reset old Moondream-era attempt counts once when moving to the Qwen model family.
        if old_model and old_model not in model_order and attempted_model is None:
            attempts = 0
            connection.execute(
                "UPDATE listings SET vision_attempts=0 WHERE listing_id=?",
                (listing_id,),
            )
            connection.commit()
        # First attempt: primary, then fallback. On later runs, try the other model first.
        ordered_models = list(model_order)
        if attempted_model in ordered_models:
            ordered_models = [m for m in ordered_models if m != attempted_model] + [attempted_model]

        for model in ordered_models:
            if attempts >= max_total_attempts:
                break
            connection.execute(
                "UPDATE listings SET vision_attempted_model=? WHERE listing_id=?",
                (model, listing_id),
            )
            connection.commit()
            try:
                result = analyze_image(
                    photo_url, title, description or "",
                    ollama_url=ollama_url, model=model, allowed_hosts=allowed_hosts,
                    timeout_seconds=int(settings.get("vision_timeout_seconds", 300)),
                    max_retries=int(settings.get("vision_http_retries", 2)),
                )
                attempts += 1
                brand_model = result.get("brand_model_guess", "unknown")
                title_key = model_key_from_text(title)
                visual_confidence = result.get("visual_confidence", "low")
                identification_basis = result.get("identification_basis", "unknown")
                ai_key = (
                    model_key_from_text(brand_model)
                    if brand_model and brand_model != "unknown"
                    and visual_confidence in {"medium", "high"}
                    and identification_basis in {"visible_label", "visible_logo_and_design"}
                    else ""
                )
                chosen_key = ai_key or title_key
                inferred_category = classify(
                    f"{title} {description or ''} {result.get('item_type', '')} {brand_model}",
                    settings.get("categories", {}),
                )
                chosen_category = inferred_category if inferred_category != "other" else old_category

                connection.execute("""
                    UPDATE listings SET model_key=?, category=?, vision_item_type=?, vision_brand_model=?,
                      vision_identification_basis=?, vision_title_consistency=?,
                      vision_condition=?, vision_damage=?, vision_accessories=?, vision_notes=?,
                      vision_confidence=?, vision_model=?, vision_attempted_model=?,
                      vision_analyzed_at=?, vision_attempts=?
                    WHERE listing_id=?
                """, (
                    chosen_key, chosen_category, result.get("item_type"), brand_model,
                    result.get("identification_basis"), result.get("title_consistency"),
                    result.get("visible_condition"), json_dumps(result.get("visible_damage", [])),
                    json_dumps(result.get("visible_accessories", [])), result.get("notes"),
                    visual_confidence, model, model,
                    datetime.now(timezone.utc).isoformat(), attempts, listing_id,
                ))
                connection.execute(
                    "UPDATE price_history SET product_key=?, category=? WHERE listing_id=?",
                    (chosen_key, chosen_category, listing_id),
                )
                connection.commit()
                stats["analysed"] += 1
                if model != primary_model:
                    stats["fallback_used"] += 1
                LOG.info(
                    "Vision analysed %s: item=%s model=%s basis=%s title_consistency=%s "
                    "condition=%s confidence=%s engine=%s",
                    listing_id[:10], result.get("item_type"), brand_model,
                    identification_basis, result.get("title_consistency"),
                    result.get("visible_condition"), visual_confidence, model,
                )
                succeeded = True
                break
            except Exception as error:
                attempts += 1
                connection.execute(
                    "UPDATE listings SET vision_attempted_model=?, vision_attempts=? WHERE listing_id=?",
                    (model, attempts, listing_id),
                )
                connection.commit()
                LOG.warning("Vision model %s failed for %s (attempt %d/%d): %s",
                            model, listing_id[:10], attempts, max_total_attempts, error)

        if not succeeded:
            stats["failed"] += 1

    return stats


def refresh_exchange_rate(settings: dict[str, Any]) -> tuple[float, str]:
    """Get the current ECB reference rate (CZK per EUR); keep configured fallback on failure."""
    fallback = float(settings.get("czk_per_eur", 25.0))
    endpoints = [
        "https://api.frankfurter.dev/v2/rate/eur/czk?providers=ecb",
        "https://api.frankfurter.dev/v2/rate/eur/czk",
    ]
    for endpoint in endpoints:
        try:
            response = requests.get(endpoint, timeout=8, headers={"User-Agent": USER_AGENT})
            response.raise_for_status()
            payload = response.json()
            rate = float(payload.get("rate"))
            if not (10.0 < rate < 40.0):
                raise ValueError(f"Unreasonable EUR/CZK rate: {rate}")
            settings["czk_per_eur"] = rate
            rate_date = str(payload.get("date") or "unknown date")
            LOG.info("EUR/CZK reference rate refreshed: 1 EUR = %.4f CZK (date=%s, source=Frankfurter/ECB)",
                     rate, rate_date)
            return rate, rate_date
        except Exception as error:
            LOG.warning("Could not refresh EUR/CZK rate from %s: %s", endpoint, error)
    LOG.warning("Using configured fallback EUR/CZK rate: %.4f", fallback)
    return fallback, "configured fallback"

def run(config_path: str = "config.yml") -> int:
    config = load_config(config_path)
    feeds = [f for f in config["feeds"] if f.get("enabled", True)]
    settings = config["settings"]
    refresh_exchange_rate(settings)
    connection = sqlite3.connect(DB_PATH)
    ensure_database(connection, config)
    total_new, scanned, alerts = 0, 0, 0
    feed_failures = []

    feed_delay = float(settings.get("feed_delay_seconds", 0.75))
    last_feed_host = None
    for feed_cfg in feeds:
        feed_host = urlparse(feed_cfg.get("url", "")).netloc
        if feed_host and feed_host == last_feed_host and feed_delay > 0:
            time.sleep(min(feed_delay, 5.0))
        entries, error = fetch_feed(feed_cfg)
        last_feed_host = feed_host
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

    vision_stats = process_pending_vision(connection, {**settings, 'categories': config['categories']})
    LOG.info(
        "Vision summary: analysed=%d failed=%d fallback_used=%d",
        vision_stats["analysed"], vision_stats["failed"], vision_stats["fallback_used"]
    )
    catalog_groups = refresh_product_catalog(connection, settings)
    retention_days = int(settings.get("data_retention_days", 180))
    retention_cutoff = (datetime.now(timezone.utc) - timedelta(days=retention_days)).isoformat()
    connection.execute("DELETE FROM price_history WHERE observed_at < ?", (retention_cutoff,))
    connection.execute("DELETE FROM shop_price_history WHERE observed_at < ?", (retention_cutoff,))
    connection.execute("DELETE FROM listings WHERE seen_at < ?", (retention_cutoff,))
    connection.execute("DELETE FROM shop_offers WHERE last_seen < ?", (retention_cutoff,))
    connection.commit()
    LOG.info("Product catalogue active model groups=%d; retention=%d days", catalog_groups, retention_days)

    # Re-evaluate recent unalerted entries on every run. This allows old listings
    # to qualify later when enough comparable offers have accumulated in the DB.
    cutoff = (datetime.now(timezone.utc) - timedelta(days=int(settings.get("alert_listing_age_days", 21)))).isoformat()
    pending = connection.execute("""
        SELECT listing_id, title, description, source, url, price, currency,
               price_eur, category, tokens, published_at, photo_url, model_key,
               vision_brand_model, vision_identification_basis, vision_title_consistency,
               vision_condition, vision_damage, vision_accessories, vision_confidence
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
            "photo_url": row[11], "model_key": row[12],
            "vision_brand_model": row[13], "vision_identification_basis": row[14],
            "vision_title_consistency": row[15], "vision_condition": row[16],
            "vision_damage": row[17], "vision_accessories": row[18],
            "vision_confidence": row[19],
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
        "shop pages=%d, shop offers parsed=%d, shop alerts=%d, shop errors=%d, robots skipped=%d",
        scanned, total_new, alerts, shop_stats.get("pages", 0),
        shop_stats.get("offers", 0), shop_stats.get("alerts", 0),
        shop_stats.get("errors", 0), shop_stats.get("robots_skipped", 0)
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
