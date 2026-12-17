import unittest
from shop_watch import parse_shop_page

class ShopWatchTests(unittest.TestCase):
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
