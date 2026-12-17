import unittest
import sqlite3
from unittest.mock import patch
from shop_watch import parse_shop_page, ensure_shop_schema, robots_permission

class ShopWatchTests(unittest.TestCase):
    def test_robots_txt_disallow_is_respected(self):
        response = type("R", (), {"status_code": 200, "text": "User-agent: *\nDisallow: /akcie\n", "raise_for_status": lambda self: None})()
        cache = {}
        with patch("shop_watch.requests.get", return_value=response):
            allowed, delay, note = robots_permission("https://shop.example/akcie", cache)
        self.assertFalse(allowed)
        self.assertIn("disallows", note)

    def test_robots_txt_404_has_no_published_rules(self):
        response = type("R", (), {"status_code": 404, "text": "", "raise_for_status": lambda self: None})()
        cache = {}
        with patch("shop_watch.requests.get", return_value=response):
            allowed, delay, note = robots_permission("https://shop.example/akcie", cache)
        self.assertTrue(allowed)
        self.assertIn("404", note)

    def test_shop_price_history_table_is_created(self):
        db = sqlite3.connect(":memory:")
        ensure_shop_schema(db)
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertIn("shop_price_history", tables)
        db.close()

    def test_shop_products_enter_shared_price_history(self):
        import app
        db = sqlite3.connect(":memory:")
        app.ensure_database(db, {
            "settings": {"czk_per_eur": 25.0},
            "categories": {"cameras": ["sony alpha", "fotoaparat"], "other": []},
        })
        robots = type("R", (), {
            "status_code": 200, "text": "User-agent: *\nAllow: /\n",
            "raise_for_status": lambda self: None,
        })()
        page_html = """
        <html><body>
          <div class="product-card">
            <h2><a href="/sony-a6400">Sony Alpha A6400 camera body</a></h2>
            <span class="price">€199</span><del>€249</del>
          </div>
        </body></html>
        """
        page = type("R", (), {
            "status_code": 200, "text": page_html,
            "raise_for_status": lambda self: None,
        })()
        with patch("shop_watch.requests.get", side_effect=[robots, page]):
            stats = __import__("shop_watch").process_shop_pages({
                "settings": {"shop_min_discount_percent": 15, "shop_min_price_eur": 15,
                             "shop_max_alerts_per_run": 5, "czk_per_eur": 25.0},
                "categories": {"cameras": ["sony alpha", "fotoaparat"], "other": []},
                "shop_pages": [{
                    "name": "Planeo SK", "url": "https://shop.example/deals",
                    "currency": "EUR", "enabled": True,
                }],
            }, db, lambda message: True)
        row = db.execute(
            "SELECT listing_id, product_key, source, price_eur, category FROM price_history"
        ).fetchone()
        self.assertEqual(stats["offers"], 1)
        self.assertTrue(row[0].startswith("shop:"))
        self.assertEqual(row[1], "sony_a6400")
        self.assertEqual(row[2], "Planeo SK")
        self.assertEqual(row[3], 199.0)
        self.assertEqual(row[4], "cameras")
        db.close()

    def test_product_card_with_price_pair(self):
        html = """
        <html><body>
        <div class="product-card">
          <h2><a href="/product/test-phone">Test Phone 256 GB</a></h2>
          <span class="price">€199</span><del>€249</del>
        </div></body></html>
        """
        page = {"name": "Test Shop", "url": "https://shop.example/deals", "currency": "EUR"}
        offers = parse_shop_page(html, page)
        products = [x for x in offers if x["kind"] == "product"]
        self.assertEqual(len(products), 1)
        self.assertEqual(products[0]["current_price"], 199.0)
        self.assertEqual(products[0]["reference_price"], 249.0)
        self.assertEqual(products[0]["currency"], "EUR")

    def test_campaign_heading_with_separate_products_link(self):
        html = """
        <html><body>
          <div class="promo">
            <h3>Slevy až 45 % na vybrané produkty značky Samsung</h3>
            <p>Platnost slevy od 1.12. do 20.12.2026</p>
            <a href="/produkty/samsung">Zobrazit produkty</a>
          </div>
        </body></html>
        """
        page = {"name": "TS Bohemia", "url": "https://shop.example/kupony", "currency": "CZK"}
        offers = parse_shop_page(html, page)
        campaigns = [x for x in offers if x["kind"] == "campaign"]
        self.assertTrue(campaigns)
        self.assertEqual(campaigns[0]["discount_percent"], 45.0)
        self.assertEqual(campaigns[0]["url"], "https://shop.example/produkty/samsung")

    def test_campaign_with_discount(self):
        html = """
        <html><body>
        <a href="/sale/tv">TV výpredaj – zľava 30 % na vybrané modely</a>
        </body></html>
        """
        page = {"name": "Test Shop", "url": "https://shop.example/deals", "currency": "EUR"}
        offers = parse_shop_page(html, page)
        campaigns = [x for x in offers if x["kind"] == "campaign"]
        self.assertEqual(len(campaigns), 1)
        self.assertEqual(campaigns[0]["discount_percent"], 30.0)

if __name__ == "__main__":
    unittest.main()
