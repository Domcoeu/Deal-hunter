# Deal Hunter AI v2 (free starter)

This version is a transparent rule-based screening tool, not an LLM-powered AI. It reads configured RSS/Atom feeds, extracts prices, applies category reference thresholds, deduplicates listings in SQLite, and sends Telegram alerts.

## Setup
1. Keep the repository secrets `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.
2. Commit these files at the repository root, preserving `.github/workflows/deal-hunter.yml`.
3. Edit `config.yml` to add only feeds that the source explicitly permits.
4. Run Actions → Deal Hunter → Run workflow.

## Important limitations
- Bazoš documents RSS channels in its Help page. This starter uses the general RSS URL as an initial source; verify that it returns entries in your environment.
- Bazoš says direct API use requires its consent. Do not use unofficial API access.
- Aukro Public API requires OAuth credentials and an API key obtained through its support.
- Do not scrape Vinted or bypass anti-bot controls; use only authorised access.
- Price thresholds are rough screening values, not verified market values or completed-sale prices.
- The scanner only alerts for listings with an extracted price and a matching category threshold. Unknown products need a later semantic valuation layer and trusted price evidence.
- GitHub Actions scheduled runs are not guaranteed to start at the exact minute.

## Telegram test
The existing workflow can send deal alerts when qualifying listings are found. Keep the separately added Telegram test step only if you still want a connection test on every run; otherwise remove it after verifying the bot.
