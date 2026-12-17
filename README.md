# Deal Hunter v4.1 — Slovakia + Czechia

A free, GitHub Actions-based marketplace and retailer promotion monitor with local image analysis, Telegram alerts, and a persistent SQLite price database.

## What it monitors

### Bazoš RSS
- Slovakia and Czechia.
- 16 public RSS feeds: general feeds plus Foto, Elektro, PC, Mobily, Šport, Auto and Stroje on both country sites.
- Uses public RSS channels, not the private Bazoš API.
- Adds a small delay between category feeds and retries only temporary network/5xx failures. It does not retry or bypass 401/403/404/410.
- Deduplicates listings by stable GUID/URL.
- Reads Bazoš' common price format such as `Product name: 80`, using the country feed's configured currency.

### Retailer promotion pages
- Planeo SK — `https://www.planeo.sk/akcie`
- Planeo CZ — `https://www.planeo.cz/akce`
- T.S. Bohemia CZ coupon campaigns — `https://www.tsbohemia.cz/akce/tsb/slevove-kupony`
- Checks each retailer's `robots.txt` before requesting its promotion page. If the route is disallowed or robots cannot be checked, the source is skipped.
- Retries temporary timeouts/5xx errors a limited number of times. It does not bypass 401/403 restrictions, CAPTCHAs, or anti-bot controls.
- Alza SK and NAY SK are disabled because the earlier GitHub runner test returned HTTP 403 for Alza and a timeout for NAY. Re-enable them only after a provider-approved feed/API or authorized access is available.
- Other retailers are not enabled until a public, permitted feed/API or clear permission is confirmed.

## Local visual AI

- Primary model: `qwen3.5:4b` via Ollama (text + image input).
- Fallback model: `qwen3.5:2b` if the primary inference fails or is unavailable.
- The model runs locally on the GitHub Actions runner. No paid AI API key or additional GitHub Secret is required.
- The workflow caches model files in GitHub Actions cache. If GitHub evicts the cache, models must be downloaded again.
- Up to 2 new listing photos are analysed per run by default to limit CPU time.
- Photos are read from Bazoš RSS descriptions and downloaded only over HTTPS from `bazos.sk` or `bazos.cz`, with an 8 MB size cap, image pixel limit, and no off-domain redirects.
- Results include visible item type, cautious brand/model guess, whether identification came from a visible label/logo or only the listing title, title/photo consistency, visible condition, visible damage and visible accessories.
- Old Moondream results are eligible for re-analysis by the Qwen model family.
- Temporary inference errors (408/429/5xx) receive limited retries. A smaller fallback model is tried if available.
- If visual AI cannot start, text/RSS and retailer scanning still continues; logs record the failure.

### Visual AI limitations
A photo cannot prove that an item works, is authentic, has a healthy battery, has no hidden faults, belongs to the seller, or includes accessories not shown. Exact-model matching only uses a visual model guess when the model reports medium/high confidence and says the identification is grounded in a visible label/logo/design. All visual analysis remains an aid for screening, not proof.

## Price database and deal scoring

- `deals.sqlite3` keeps listings, visual analysis, retailer offers, and price observations.
- `price_history` saves the initial asking price and subsequent price changes for each Bazoš listing and monitored retailer offer.
- `product_catalog` groups latest observations by cautious brand/model key and calculates median/min/max advertised prices.
- Comparables include Bazoš and retailer products when model key/category/title match.
- Model keys normalize common aliases and variants (for example Sony Alpha A6400, Samsung S24 Ultra, iPhone Pro/Max variants) to reduce mismatches.
- EUR/CZK conversion uses the latest ECB reference rate exposed by Frankfurter's no-key API, with the configured `czk_per_eur` value as a fallback.
- Deal alerts require at least 3 comparable observations, a minimum 25% price gap, and a minimum deal score of 60 by default.
- Shop promotion alerts require an explicit discount/reference price or a detected historical price drop (default minimum 15%).
- The price database records asking prices, not completed-sale prices. Similarity/model matching can be imperfect, so Telegram alerts include sample comparisons and a confidence level rather than claiming a guaranteed market value.
- Listing and price-history data older than 180 days are pruned by default.

## GitHub setup

1. Upload the contents of this folder to the repository root, preserving `.github/workflows` and all files in `tests`.
2. Keep the existing GitHub Actions repository secrets:
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_CHAT_ID`
3. Run **Actions → Deal Hunter → Run workflow** to test.
4. The workflow is also scheduled every 3 hours (GitHub may delay scheduled starts).

Do not put Telegram credentials in `config.yml`, source code, or repository files.

## Files
- `app.py` — feed scanning, database migration, price matching, catalog, deal scoring and Telegram alerts.
- `vision.py` — safe photo extraction/download and local Ollama vision analysis.
- `product_identity.py` — shared model identity and product-key normalization.
- `shop_watch.py` — robots-aware public retailer promotion monitor and shop price history.
- `config.yml` — feeds, categories, thresholds and enabled shop pages.
- `.github/workflows/deal-hunter.yml` — GitHub Actions workflow.
- `tests/` — parser, migration, shop, vision and integration tests.

## Important implementation rules

- Bazoš public RSS is used; direct/private API calls are not used.
- Vinted automation/scraping is not enabled. Use only a provider-authorized integration if one becomes available.
- Retailer robots.txt rules are checked before shop pages are requested. Unknown robots status fails closed.
- The code does not log in, bypass CAPTCHA, rotate identities, bypass rate limits, or circumvent access restrictions.
- If a retailer returns 403, that source stays disabled until an authorized method is available.
