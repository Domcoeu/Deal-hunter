# Deal Hunter AI – starter MVP

Bezplatný, rozšíriteľný monitor ponúk s Telegram upozorneniami. Táto prvá verzia je **pravidlový skener**, nie plnohodnotný AI model: číta RSS/Atom feedy, hľadá cenu, priradí kategóriu podľa kľúčových slov, porovná ju s referenčnou cenou v `config.yml`, ukladá už videné inzeráty do SQLite a upozorní na nové ponuky s nastavenou zľavou.

## Dôležité limity

- Program nevie automaticky prehľadať „všetky inzeráty na internete“. Potrebuje konkrétne povolené RSS/Atom feedy alebo autorizované API.
- Bazoš povoľuje priame API napojenie len so súhlasom prevádzkovateľa. Vinted zakazuje neautorizované boty, scraping a crawlovanie. Tento projekt tieto obmedzenia neobchádza.
- RSS feedy nie sú jednotné: niektoré neobsahujú cenu v texte, a preto sa inzerát nezaradí do cenového hodnotenia.
- Referenčné ceny v `config.yml` sú len počiatočné orientačné hodnoty. Pred reálnym použitím ich treba nastaviť podľa konkrétnych modelov a trhu.
- Bezplatný režim nepoužíva platené AI API. Prvá verzia robí transparentné pravidlové skórovanie; AI klasifikátor môžeme pridať neskôr, ak bude dostupný bezplatný model alebo lokálne LLM.

## Spustenie lokálne

1. Nainštaluj Python 3.11+.
2. V priečinku projektu spusti `pip install -r requirements.txt`.
3. Skopíruj `.env.example` do `.env` a nastav Telegram údaje (lokálne ich môžeš exportovať ako premenné prostredia).
4. Pridaj povolené RSS/Atom feedy do `config.yml`.
5. Uprav kategórie a referenčné ceny.
6. Spusti `python app.py`.

## Telegram bot

1. V Telegrame otvor `@BotFather`, vytvor bota cez `/newbot`.
2. Skopíruj bot token. Nikdy ho nevkladaj do GitHub repozitára ani do `config.yml`.
3. Otvor chat s novým botom a pošli mu `/start`.
4. Zisti svoje chat ID cez dôveryhodný Telegram bot/API spôsob; token a chat ID ulož ako GitHub repository secrets:
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_CHAT_ID`

## Bezplatný cloud cez GitHub Actions

1. Vytvor nový GitHub repository (ideálne private).
2. Nahraj celý obsah projektu.
3. V Settings → Secrets and variables → Actions pridaj obe secrets vyššie.
4. V Actions povoľ workflow `Deal Hunter`.
5. Spusť ho ručne cez `Run workflow`; potom sa bude spúšťať podľa cron plánu približne každé 3 hodiny.

GitHub plánované workflowy nemusia začať presne v minúte uvedenej v cron a môžu byť oneskorené. Bezplatné limity a pravidlá GitHub Actions sa môžu meniť.

## Ako pridávať zdroje

Do `config.yml` pridávaj len:
- verejné RSS/Atom feedy, ktoré zdroj povoľuje používať, alebo
- API, ku ktorému máš platné oprávnenie (API konektor bude treba doprogramovať podľa jeho dokumentácie).

Nevkladaj prihlasovacie údaje do feed URL. Neobchádzaj CAPTCHA, prihlasovanie, limity ani technické blokácie.

## Čo bude nasledovať

- presnejšie rozpoznávanie značiek/modelov a cien,
- porovnanie s historickými cenami a ďalšími ponukami,
- odhad celkových nákladov vrátane dopravy,
- detekcia podozrivých inzerátov a falzifikátov,
- webový dashboard,
- samostatné legálne konektory pre jednotlivé slovenské a české zdroje.

## Upozornenie

Automatické skóre nie je potvrdenie, že ide o dobrú kúpu. Pred nákupom vždy over stav, funkčnosť, pravosť, predajcu, cenu dopravy a podmienky ochrany kupujúceho.
