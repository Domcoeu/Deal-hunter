from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

LOG = logging.getLogger("deal_hunter.shopwatch")
HEADERS = {
    "User-Agent": "DealHunter/3.1 (polite public promotion-page monitor)",
    "Accept": "text/html,application/xhtml+xml,application/ld+json;q=0.9,*/*;q=0.7",
}

PROMO_WORDS = (
    "zľava", "zlava", "zľavy", "zlavy", "sleva", "slevy", "akcia",
    "akcie", "akční", "akční", "cashback", "kupón", "kupon", "výpredaj",
    "vypredaj", "výprodej", "sleva", "slev",
)

def ensure_shop_schema(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS shop_offers (
            offer_id TEXT PRIMARY KEY,
            store TEXT NOT NULL,
            title TEXT NOT NULL,
            url TEXT NOT NULL,
            currency TEXT,
            current_price REAL,
            reference_price REAL,
            discount_percent REAL,
            kind TEXT NOT NULL,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            last_price REAL,
            pending INTEGER NOT NULL DEFAULT 0,
            alerted INTEGER NOT NULL DEFAULT 0,
            source_page TEXT
        )
    """)
    connection.execute("CREATE INDEX IF NOT EXISTS idx_shop_pending ON shop_offers(pending, alerted)")
    connection.commit()

def _iter_jsonld(value):
    if isinstance(value, list):
        for item in value:
            yield from _iter_jsonld(item)
    elif isinstance(value, dict):
        yield value
        for key in ("@graph", "mainEntity", "itemListElement", "item", "offers"):
            if key in value:
                yield from _iter_jsonld(value[key])

def _money_values(text, default_currency):
    text = str(text or "").replace("\xa0", " ")
    currency_patterns = [
        (r"(\d[\d\s.,]*)\s*(?:€|EUR)\b", "EUR"),
        (r"(\d[\d\s.,]*)\s*(?:Kč|Kc|CZK)\b", "CZK"),
        (r"(?:€|EUR)\s*(\d[\d\s.,]*)", "EUR"),
        (r"(?:Kč|Kc|CZK)\s*(\d[\d\s.,]*)", "CZK"),
    ]
    values = []
    for pattern, currency in currency_patterns:
        for match in re.finditer(pattern, text, re.IGNORECASE):
            raw = re.sub(r"\s", "", match.group(1))
            if "," in raw and "." in raw:
                if raw.rfind(",") > raw.rfind("."):
                    raw = raw.replace(".", "").replace(",", ".")
                else:
                    raw = raw.replace(",", "")
            elif "," in raw or "." in raw:
                sep = "," if "," in raw else "."
                tail = raw.rsplit(sep, 1)[-1]
                raw = raw.replace(sep, "") if len(tail) == 3 else raw.replace(sep, ".")
            try:
                amount = float(raw)
                if amount > 0:
                    values.append((amount, currency))
            except ValueError:
                continue
    # keep source order and avoid duplicates
    seen = set()
    ordered = []
    for item in sorted(values, key=lambda x: text.find(str(int(x[0])))):
        if item not in seen:
            seen.add(item)
            ordered.append(item)
    if not ordered and default_currency in ("EUR", "CZK"):
        # Don't infer bare numeric values from arbitrary page text.
        return []
    return ordered

def _discount_percent(text):
    text = str(text or "").replace(",", ".")
    matches = re.findall(r"(?<!\d)(\d{1,2}(?:\.\d+)?)\s*%", text)
    vals = []
    for value in matches:
        try:
            number = float(value)
            if 5 <= number <= 95:
                vals.append(number)
        except ValueError:
            pass
    return max(vals) if vals else None

def _absolute_link(href, base_url):
    if not href:
        return ""
    link = urljoin(base_url, href.strip())
    parsed = urlparse(link)
    return link if parsed.scheme in ("http", "https") else ""

def _offer_id(store, url, title):
    raw = f"{store}|{url or title}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()

def _jsonld_offers(soup, page_cfg):
    offers = []
    for script in soup.find_all("script", attrs={"type": re.compile("ld\\+json", re.I)}):
        raw = script.string or script.get_text(" ", strip=True)
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue
        for node in _iter_jsonld(data):
            typ = node.get("@type", [])
            if isinstance(typ, str):
                typ = [typ]
            if not any(str(t).lower() == "product" for t in typ):
                continue
            title = str(node.get("name") or "").strip()
            raw_url = node.get("url") or page_cfg["url"]
            url = _absolute_link(str(raw_url), page_cfg["url"])
            raw_offers = node.get("offers") or {}
            if isinstance(raw_offers, list):
                raw_offers = raw_offers[0] if raw_offers else {}
            if isinstance(raw_offers, list) or not isinstance(raw_offers, dict):
                continue
            price = raw_offers.get("price") or raw_offers.get("lowPrice")
            currency = raw_offers.get("priceCurrency") or page_cfg.get("currency")
            try:
                price = float(str(price).replace(",", "."))
            except (TypeError, ValueError):
                continue
            if price <= 0 or currency not in ("EUR", "CZK") or not title or not url:
                continue
            reference = raw_offers.get("highPrice") or node.get("highPrice")
            try:
                reference = float(str(reference).replace(",", ".")) if reference else None
            except ValueError:
                reference = None
            discount = ((reference - price) / reference * 100) if reference and reference > price else None
            offers.append({
                "store": page_cfg["name"], "title": title, "url": url,
                "currency": currency, "current_price": price,
                "reference_price": reference, "discount_percent": discount,
                "kind": "product", "source_page": page_cfg["url"],
            })
    return offers

def _product_cards(soup, page_cfg):
    offers = []
    seen_urls = set()
    # Semantic Product tags first.
    cards = soup.select('[itemtype*="Product"], article, li[class*="product"], div[class*="product-card"], div[class*="productbox"], div[class*="product-item"], div[class*="productTile"]')
    for card in cards:
        # Keep reasonably sized containers to avoid swallowing an entire category page.
        text = card.get_text(" ", strip=True)
        if not text or len(text) > 4000:
            continue
        anchor = card.select_one('h2 a[href], h3 a[href], a[itemprop="url"][href], a[href*="/produkt"], a[href*="/p/"]')
        if not anchor:
            candidates = card.find_all("a", href=True)
            anchor = next((a for a in candidates if len(a.get_text(" ", strip=True)) >= 8), None)
        if not anchor:
            continue
        title = anchor.get_text(" ", strip=True)
        url = _absolute_link(anchor.get("href"), page_cfg["url"])
        if not title or not url or url in seen_urls:
            continue
        values = _money_values(text, page_cfg.get("currency"))
        if not values:
            # Try explicit schema price metadata within this card.
            price_node = card.select_one('[itemprop="price"], [class*="price"], [data-price]')
            if price_node:
                raw = price_node.get("content") or price_node.get("data-price") or price_node.get_text(" ", strip=True)
                values = _money_values(raw, page_cfg.get("currency"))
        if not values:
            continue
        current, currency = values[0]
        reference = values[1][0] if len(values) > 1 and values[1][1] == currency else None
        if reference is not None and reference <= current:
            reference = None
        discount = ((reference - current) / reference * 100) if reference else _discount_percent(text)
        if not reference and not discount:
            # We still store the price for future historical price-drop comparisons.
            pass
        offers.append({
            "store": page_cfg["name"], "title": title, "url": url,
            "currency": currency, "current_price": current,
            "reference_price": reference, "discount_percent": discount,
            "kind": "product", "source_page": page_cfg["url"],
        })
        seen_urls.add(url)
    return offers

def _campaign_cards(soup, page_cfg):
    offers = []
    for anchor in soup.find_all("a", href=True):
        title = re.sub(r"\s+", " ", anchor.get_text(" ", strip=True)).strip()
        if len(title) < 12 or len(title) > 240:
            continue
        lower = title.lower()
        if not any(word in lower for word in PROMO_WORDS) and not _discount_percent(title):
            continue
        url = _absolute_link(anchor.get("href"), page_cfg["url"])
        if not url or url == page_cfg["url"]:
            continue
        if urlparse(url).netloc != urlparse(page_cfg["url"]).netloc:
            continue
        discount = _discount_percent(title)
        if discount is None:
            continue
        offers.append({
            "store": page_cfg["name"], "title": title, "url": url,
            "currency": page_cfg.get("currency"), "current_price": None,
            "reference_price": None, "discount_percent": discount,
            "kind": "campaign", "source_page": page_cfg["url"],
        })
    return offers

def parse_shop_page(html_text, page_cfg):
    soup = BeautifulSoup(html_text, "html.parser")
    offers = _jsonld_offers(soup, page_cfg)
    if not offers:
        offers = _product_cards(soup, page_cfg)
    offers.extend(_campaign_cards(soup, page_cfg))
    unique = {}
    for offer in offers:
        unique[_offer_id(offer["store"], offer["url"], offer["title"])] = offer
    return list(unique.values())

def _message(offer, drop):
    if offer["kind"] == "campaign":
        return (
            f'🏷️ AKCIA V E-SHOPE — {offer["store"]}\n'
            f'{offer["title"]}\n'
            f'Uvedená zľava: až {offer["discount_percent"]:.0f}%\n'
            f'{offer["url"]}\n\n'
            'Poznámka: zľava sa môže vzťahovať len na vybrané produkty alebo vyžadovať kód. '
            'Skontroluj pravidlá a platnosť akcie.'
        )
    price = f'{offer["current_price"]:g} {offer["currency"]}'
    detail = ""
    if offer.get("reference_price"):
        detail = f'\nPôvodná/referenčná cena na stránke: {offer["reference_price"]:g} {offer["currency"]}'
    if drop is not None:
        detail += f'\nZistený pokles oproti predchádzajúcej kontrole: {drop:.1f}%'
    if offer.get("discount_percent") is not None:
        detail += f'\nUvedená zľava: {offer["discount_percent"]:.1f}%'
    return (
        f'🛒 E-SHOP DEAL — {offer["store"]}\n'
        f'{offer["title"]}\n'
        f'Aktuálna cena: {price}{detail}\n'
        f'{offer["url"]}\n\n'
        'Over aktuálnu dostupnosť, dopravu a podmienky zľavy priamo v obchode.'
    )

def process_shop_pages(config, connection, telegram_send):
    pages = [p for p in (config.get("shop_pages") or []) if p.get("enabled", True)]
    settings = config.get("settings") or {}
    min_discount = float(settings.get("shop_min_discount_percent", 15))
    min_price = float(settings.get("shop_min_price_eur", 15))
    max_alerts = int(settings.get("shop_max_alerts_per_run", 5))
    stats = {"pages": 0, "offers": 0, "alerts": 0, "errors": 0}
    for page_cfg in pages:
        stats["pages"] += 1
        try:
            response = requests.get(page_cfg["url"], timeout=25, headers=HEADERS)
            response.raise_for_status()
            offers = parse_shop_page(response.text, page_cfg)
            stats["offers"] += len(offers)
            LOG.info("Shop page %s: parsed %d offers", page_cfg["name"], len(offers))
            now = datetime.now(timezone.utc).isoformat()
            for offer in offers:
                oid = _offer_id(offer["store"], offer["url"], offer["title"])
                old = connection.execute(
                    "SELECT current_price, alerted, pending FROM shop_offers WHERE offer_id = ?",
                    (oid,)
                ).fetchone()
                previous_price = old[0] if old else None
                drop = None
                if offer["current_price"] and previous_price and previous_price > offer["current_price"]:
                    drop = (previous_price - offer["current_price"]) / previous_price * 100
                discount = offer.get("discount_percent")
                if drop is not None and (discount is None or drop > discount):
                    offer["discount_percent"] = drop
                elif drop is not None:
                    offer["discount_percent"] = max(discount or 0, drop)
                # First-time campaigns / explicit displayed markdowns may alert immediately.
                # Price-only products alert on a future historical price drop.
                qualifies = (
                    offer["kind"] == "campaign" and discount is not None and discount >= min_discount
                ) or (
                    offer["kind"] == "product" and offer["discount_percent"] is not None
                    and offer["discount_percent"] >= min_discount
                    and (offer["current_price"] is None or (
                        offer["currency"] == "EUR" and offer["current_price"] >= min_price
                    ) or (
                        offer["currency"] == "CZK" and offer["current_price"] >= min_price * 20
                    ))
                )
                if old is None:
                    connection.execute("""
                        INSERT OR IGNORE INTO shop_offers
                        (offer_id, store, title, url, currency, current_price, reference_price,
                         discount_percent, kind, first_seen, last_seen, last_price, pending, alerted, source_page)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                    """, (
                        oid, offer["store"], offer["title"], offer["url"], offer.get("currency"),
                        offer.get("current_price"), offer.get("reference_price"),
                        offer.get("discount_percent"), offer["kind"], now, now,
                        offer.get("current_price"), 1 if qualifies else 0, offer["source_page"],
                    ))
                else:
                    # Do not alert a static listing repeatedly; only queue an explicit newly detected discount or a real price drop.
                    re_alert = bool(qualifies and drop is not None and drop >= min_discount and old[1])
                    pending = 1 if qualifies and (drop is not None or not old[1]) else old[2]
                    alerted_state = 0 if re_alert else old[1]
                    connection.execute("""
                        UPDATE shop_offers SET title=?, currency=?, current_price=?, reference_price=?,
                        discount_percent=?, kind=?, last_seen=?, last_price=?, pending=?, alerted=?, source_page=?
                        WHERE offer_id=?
                    """, (
                        offer["title"], offer.get("currency"), offer.get("current_price"),
                        offer.get("reference_price"), offer.get("discount_percent"), offer["kind"],
                        now, offer.get("current_price"), pending, alerted_state, offer["source_page"], oid,
                    ))
                connection.commit()
        except requests.RequestException as error:
            stats["errors"] += 1
            LOG.warning("Shop page %s failed: %s", page_cfg.get("name"), error)
        except Exception:
            stats["errors"] += 1
            LOG.exception("Could not parse shop page %s", page_cfg.get("name"))

    # Dispatch pending deals in descending discount order.
    pending_rows = connection.execute("""
        SELECT offer_id, store, title, url, currency, current_price, reference_price,
               discount_percent, kind
        FROM shop_offers WHERE pending=1 AND alerted=0
        ORDER BY COALESCE(discount_percent, 0) DESC, last_seen DESC LIMIT ?
    """, (max_alerts,)).fetchall()
    for row in pending_rows:
        offer = {
            "store": row[1], "title": row[2], "url": row[3], "currency": row[4],
            "current_price": row[5], "reference_price": row[6],
            "discount_percent": row[7], "kind": row[8],
        }
        # Historical drop is already stored as discount_percent if detected.
        if telegram_send(_message(offer, None)):
            connection.execute(
                "UPDATE shop_offers SET pending=0, alerted=1 WHERE offer_id=?",
                (row[0],),
            )
            connection.commit()
            stats["alerts"] += 1
    return stats
