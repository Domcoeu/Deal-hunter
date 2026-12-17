import unittest
from app import parse_price, clean_html, tokenize_product, similarity, classify

class DealHunterParserTests(unittest.TestCase):
    def test_bazos_colon_price(self):
        title = "Opel Antara 2.2 Cdti Chevrolet Captiva 2.2 D spojková sada: 80"
        self.assertEqual(parse_price(title, "EUR"), (80.0, "EUR"))

    def test_explicit_euro_price(self):
        self.assertEqual(parse_price("Sony camera 250 €", "EUR"), (250.0, "EUR"))

    def test_explicit_czk_price(self):
        self.assertEqual(parse_price("Notebook 12 500 Kč", "EUR"), (12500.0, "CZK"))

    def test_no_currency_and_no_default_is_unknown(self):
        self.assertEqual(parse_price("Product: 80", None), (None, None))

    def test_html_cleanup(self):
        self.assertIn("Description", clean_html("<b>Description</b>"))

    def test_title_similarity(self):
        a = tokenize_product("Sony Alpha A7 III telo")
        b = tokenize_product("Sony Alpha A7 III body")
        self.assertGreaterEqual(similarity(a, b), 0.42)

    def test_category(self):
        self.assertEqual(classify("Sony Alpha A7 fotoaparat", {"cameras": ["fotoaparat"]}), "cameras")

if __name__ == "__main__":
    unittest.main()
