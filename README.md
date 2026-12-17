# Deal Hunter v3 — Slovak/Czech RSS bargain monitor

## What it does
- Reads permitted Bazoš RSS feeds for Slovakia and Czechia.
- Extracts listing prices, including Bazoš titles ending in `: 80`.
- Converts CZK to EUR using the configurable approximate rate in `config.yml`.
- Classifies broad product categories and matches similar listing titles.
- Builds a history of observed asking prices in SQLite.
- Sends Telegram alerts only when it has at least 3 similar comparisons and the price is at least 25% below their median.
- Re-evaluates recent listings on later runs as more comparisons arrive.
- Deduplicates listings and keeps the database in the repository.

## Honest valuation limits
This is a no-paid-API comparison engine, not a generative LLM. It compares current asking prices in its own RSS history; these are NOT confirmed completed-sale prices. Similarity matching can be imperfect, so Telegram messages include sample comparisons and a confidence indicator. It deliberately does not claim a reliable value when there are too few comparables.

A fresh database needs time to accumulate similar listings before it can produce high-confidence comparisons. It may send no bargain alerts at first.

## Install / update
Upload the contents of this ZIP into the repository root, replacing:
- `app.py`
- `config.yml`
- `requirements.txt`
- `.gitignore`
- `.github/workflows/deal-hunter.yml`

Keep `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in GitHub Actions Secrets. Do not put credentials in the repository.

## Sources and access
- Bazoš help pages document RSS channels. Use the RSS endpoints configured here.
- Direct Bazoš API use requires the site's consent; this project uses RSS, not its private API.
- Aukro public API requires OAuth credentials and an API key from Aukro support; it is not enabled until those credentials are obtained.
- Do not scrape Vinted or bypass its anti-bot controls. Vinted terms prohibit external bots/scrapers unless authorised.
- Sbazar is not enabled until a documented, permitted feed/API is confirmed.

## Free operation
GitHub Actions scheduled runs every three hours. GitHub may delay scheduled starts. The repository must remain public for the usual free GitHub Actions allowance on GitHub Free, subject to GitHub's current plan limits.

## Settings
Edit `config.yml` to change currencies, categories, similarity threshold, comparison minimum, discount threshold, or alert limit.


## E-shop promotion watcher (experimental)
This release also checks public promotion landing pages for:
- Alza Slovakia — https://www.alza.sk/vypredaj-akcia-zlava/e0.html
- NAY Slovakia — https://www.nay.sk/nay-zlavy-2
- Planeo Czechia — https://www.planeo.cz/akce

The watcher makes one normal HTTP request per enabled landing page during each scheduled run (currently every 3 hours), with no login, anti-bot bypass, private APIs, or checkout access. It prefers Schema.org JSON-LD Product/Offer data and falls back to conservative product-card parsing. If a website changes its markup or does not expose structured product data, the run log will show a lower parsed-offer count; the parser should then be adapted using a permitted source.

Retail product notifications are sent only when the page provides an explicit discount/reference price or a later run detects a price drop. Campaign-page notifications require a displayed discount percentage. A first observation of a product with no reference price is stored as a baseline and does not trigger a speculative alert.

Sources not included:
- Promo Magpie's published feeds are readable, but their feed terms prohibit using the data to populate another app/feed without written permission. We therefore do not include those feeds unless permission is obtained.
- Heureka's Bidding Data API is a paid service/API for merchants and partners, so it is not assumed to be free.
- Datart and Andreashop are not enabled in this version pending a confirmed automation-friendly feed/permission and a tested parser.

## What to check after installation
In GitHub Actions logs, look for:
`Shop page Alza SK — Cenové bomby: parsed ... offers`
`Shop page NAY SK — Naj zľavy: parsed ... offers`
`Shop page Planeo CZ — Akce: parsed ... offers`
A page can return zero structured offers without failing the workflow. If so, send the log lines and we can adjust the parser for that source.


## Database migration in v3.1.1
This update adds an in-place SQLite migration for older `listings` table schemas.
It adds missing columns before indexes are created, preserves existing rows, repairs
blank/duplicate IDs, and converts known EUR/CZK legacy prices to EUR. Do not delete
`deals.sqlite3`; the migration is designed to keep it.


## Deal Hunter v4 — visual AI and price history
- Extracts the first HTTPS image URL from Bazoš RSS item descriptions.
- Downloads only image links whose hosts are `bazos.sk` or `bazos.cz`; maximum image size 8 MB.
- Resizes images and asks the local Ollama Moondream vision model to describe visible product type, cautious brand/model guess, visible wear/damage, and visible accessories.
- Does not claim an item works or infer hidden faults/authenticity from a photo.
- Stores visual results in SQLite and does not repeatedly analyse the same listing once completed.
- Analyses up to 3 priced listing photos per scheduled run by default.
- Builds a `price_history` database with one observation when a listing is first seen and a new observation when its asking price changes. These are advertised asking prices, not completed-sale prices.
- Uses the AI brand/model guess only as a tentative matching key; it is not guaranteed to be correct.

### Free local vision runtime
The workflow runs quantized `moondream:1.8b-v2-q2_K` locally through Ollama on the GitHub runner. No additional AI API token or paid inference service is required. The model is approximately 1.5 GB. GitHub Actions caches the model under `~/.ollama/models` so later runs can reuse it. Model cache may be evicted under GitHub's 10 GB default repository cache limit or 7-day inactivity policy; if evicted, it is downloaded again.

The standard `ubuntu-latest` runner for a public repository has 4 vCPU and 16 GB RAM, and standard public-repository runners are free under GitHub's published terms. Private repositories use included compute allowances instead. CPU inference is slower than GPU inference.

If visual AI is not available during a run (for example, if the model download fails), the text and shop scanners still run and log the image-analysis failure. The system retries an image up to three times.

### Enable / disable
`settings.vision_enabled: true` enables image analysis. Set it to `false` in `config.yml` to disable vision. `max_vision_analyses_per_run` controls how many photos are examined each run.
