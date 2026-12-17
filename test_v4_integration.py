import sqlite3
import unittest
from unittest.mock import patch

import app

class V4IntegrationTests(unittest.TestCase):
    def config(self):
        return {
            "settings": {"czk_per_eur": 25.0},
            "categories": {"cameras": ["fotoaparat", "sony alpha"], "televisions": ["television", "tv"], "other": []},
        }

    def test_model_key_normalizes_family_words(self):
        self.assertEqual(app.model_key_from_text("Sony Alpha A6400 fotoaparat"), "sony_a6400")
        self.assertEqual(app.model_key_from_text("Sony A6400 body"), "sony_a6400")
        self.assertEqual(app.model_key_from_text("Canon EOS R6"), "canon_r6")
        self.assertEqual(app.model_key_from_text("Canon R6 body"), "canon_r6")
        self.assertEqual(app.model_key_from_text("Samsung Galaxy S24 Ultra"), "samsung_s24_ultra")
        self.assertEqual(app.model_key_from_text("Samsung S24 Ultra"), "samsung_s24_ultra")

    def test_model_key_preserves_product_variants(self):
        self.assertEqual(app.model_key_from_text("Samsung Galaxy S24 Ultra"), "samsung_s24_ultra")
        self.assertEqual(app.model_key_from_text("Apple iPhone 15 Pro Max"), "apple_iphone_15_pro_max")
        self.assertEqual(app.model_key_from_text("PlayStation 5"), "playstation_5")
        self.assertEqual(app.model_key_from_text("PS5"), "playstation_5")
        self.assertNotEqual(
            app.model_key_from_text("iPhone 15"),
            app.model_key_from_text("iPhone 15 Pro Max"),
        )

    def test_visual_minor_scratch_is_less_severe_than_cracked_item(self):
        minor = app.condition_multiplier("camera", '["scratch"]')
        severe = app.condition_multiplier("camera", '["cracked"]')
        self.assertGreater(minor, severe)
        self.assertEqual(minor, 0.82)
        self.assertEqual(severe, 0.55)

    def test_extracts_photo_and_price_from_bazos_feed_item(self):
        entry = {
            "title": "Sony Alpha A6400 fotoaparat: 230",
            "summary": '<img src="https://www.bazos.sk/img/test.jpg" /> Zachovaly stav',
            "link": "https://www.bazos.sk/inzerat/123/example.php",
            "guid": "https://www.bazos.sk/inzerat/123/example.php",
            "published": "Thu, 17 Dec 2026 17:36:25 +0100",
        }
        feed = {"name": "Bazos SK", "default_currency": "EUR"}
        result = app.extract_listing(entry, feed, self.config())
        self.assertIsNotNone(result)
        self.assertEqual(result["price"], 230.0)
        self.assertEqual(result["currency"], "EUR")
        self.assertEqual(result["photo_url"], "https://www.bazos.sk/img/test.jpg")
        self.assertEqual(result["category"], "cameras")

    def test_comparables_include_shop_prices_from_shared_history(self):
        db = sqlite3.connect(":memory:")
        app.ensure_database(db, self.config())
        listing = {
            "listing_id": "bazos-current", "title": "Sony Alpha A6400 fotoaparat",
            "description": "Good condition", "source": "Bazos SK",
            "url": "https://www.bazos.sk/inzerat/current", "price": 220.0,
            "currency": "EUR", "price_eur": 220.0, "category": "cameras",
            "tokens": ["sony", "alpha", "a6400"], "published_at": "",
            "photo_url": None, "model_key": "sony_alpha_a6400",
        }
        app.save_or_update(db, listing)
        db.execute("""
            INSERT INTO price_history
            (listing_id, product_key, title, source, price, currency, price_eur, category, observed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            "shop:planeo-offer", "sony_alpha_a6400", "Sony Alpha A6400 mirrorless camera",
            "Planeo SK", 299.0, "EUR", 299.0, "cameras",
            "2026-12-17T17:00:00+00:00",
        ))
        db.commit()
        comps = app.find_comparables(db, listing, days=180, min_similarity=0.42)
        self.assertEqual(len(comps), 1)
        self.assertEqual(comps[0]["source"], "Planeo SK")
        self.assertTrue(comps[0]["exact_model"])
        self.assertEqual(comps[0]["price_eur"], 299.0)
        db.close()

    def test_product_catalog_aggregates_latest_cross_source_prices(self):
        db = sqlite3.connect(":memory:")
        app.ensure_database(db, self.config())
        now = "2026-12-17T17:00:00+00:00"
        for item_id, title, source, price in [
            ("bazos-a", "Sony Alpha A6400", "Bazos SK", 220.0),
            ("shop-a", "Sony Alpha A6400 mirrorless", "Planeo SK", 299.0),
        ]:
            db.execute("""
                INSERT INTO price_history
                (listing_id, product_key, title, source, price, currency, price_eur, category, observed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (item_id, "sony_alpha_a6400", title, source, price, "EUR", price, "cameras", now))
        db.commit()
        count = app.refresh_product_catalog(db, {"catalog_window_days": 180, "catalog_min_samples": 2})
        row = db.execute(
            "SELECT sample_count, median_price_eur, min_price_eur, max_price_eur FROM product_catalog WHERE product_key='sony_alpha_a6400'"
        ).fetchone()
        self.assertEqual(count, 1)
        self.assertEqual(row, (2, 259.5, 220.0, 299.0))
        db.close()

    def test_saves_first_price_observation_and_price_change(self):
        db = sqlite3.connect(":memory:")
        app.ensure_database(db, self.config())
        listing = {
            "listing_id": "listing-1", "title": "Sony Alpha A6400 fotoaparat",
            "description": "Good condition", "source": "Bazos SK",
            "url": "https://www.bazos.sk/inzerat/1", "price": 230.0,
            "currency": "EUR", "price_eur": 230.0, "category": "cameras",
            "tokens": ["sony", "alpha", "a6400"], "published_at": "",
            "photo_url": "https://www.bazos.sk/img/test.jpg",
            "model_key": "sony_alpha_a6400",
        }
        self.assertTrue(app.save_or_update(db, listing))
        self.assertFalse(app.save_or_update(db, listing))
        listing["price"] = 210.0
        listing["price_eur"] = 210.0
        self.assertFalse(app.save_or_update(db, listing))
        count = db.execute("SELECT COUNT(*) FROM price_history WHERE listing_id='listing-1'").fetchone()[0]
        self.assertEqual(count, 2)
        latest_price = db.execute("SELECT price FROM listings WHERE listing_id='listing-1'").fetchone()[0]
        self.assertEqual(latest_price, 210.0)
        db.close()

    def test_vision_primary_failure_uses_fallback_model(self):
        db = sqlite3.connect(":memory:")
        app.ensure_database(db, self.config())
        listing = {
            "listing_id": "listing-fallback", "title": "Sony Alpha A6400",
            "description": "Camera", "source": "Bazos SK",
            "url": "https://www.bazos.sk/inzerat/fallback", "price": 220.0,
            "currency": "EUR", "price_eur": 220.0, "category": "cameras",
            "tokens": ["sony", "alpha", "a6400"], "published_at": "",
            "photo_url": "https://www.bazos.sk/img/test.jpg",
            "model_key": "sony_alpha_a6400",
        }
        app.save_or_update(db, listing)
        fake_tags = type("R", (), {
            "raise_for_status": lambda self: None,
            "json": lambda self: {"models": [{"name": "qwen3.5:4b"}, {"name": "qwen3.5:2b"}]}
        })()
        fake_result = {
            "item_type": "camera", "brand_model_guess": "Sony A6400",
            "identification_basis": "visible_logo_and_design",
            "title_consistency": "consistent",
            "visible_condition": "good", "visible_damage": [],
            "visible_accessories": ["lens"], "visual_confidence": "medium",
            "notes": "Camera and lens visible.", "model": "qwen3.5:2b",
        }
        calls = []
        def fake_analyze(*args, **kwargs):
            calls.append(kwargs["model"])
            if kwargs["model"] == "qwen3.5:4b":
                raise RuntimeError("simulated transient server error")
            return fake_result
        with patch.object(app.requests, "get", return_value=fake_tags), \
             patch.object(app, "analyze_image", side_effect=fake_analyze):
            stats = app.process_pending_vision(db, {
                "vision_enabled": True, "max_vision_analyses_per_run": 2,
                "allowed_image_hosts": ["bazos.sk", "bazos.cz"],
                "vision_timeout_seconds": 30, "vision_http_retries": 0,
            })
        row = db.execute(
            "SELECT vision_model, vision_attempts, vision_brand_model FROM listings WHERE listing_id='listing-fallback'"
        ).fetchone()
        self.assertEqual(calls, ["qwen3.5:4b", "qwen3.5:2b"])
        self.assertEqual(stats["analysed"], 1)
        self.assertEqual(stats["fallback_used"], 1)
        self.assertEqual(row[0], "qwen3.5:2b")
        self.assertEqual(row[1], 2)
        self.assertEqual(row[2], "Sony A6400")
        db.close()

    def test_vision_can_enrich_category_from_photo_description(self):
        db = sqlite3.connect(":memory:")
        app.ensure_database(db, self.config())
        listing = {
            "listing_id": "listing-tv", "title": "Elektronika: 200",
            "description": "Predam, malo pouzivany", "source": "Bazos SK",
            "url": "https://www.bazos.sk/inzerat/tv", "price": 200.0,
            "currency": "EUR", "price_eur": 200.0, "category": "other",
            "tokens": ["elektronika"], "published_at": "",
            "photo_url": "https://www.bazos.sk/img/tv.jpg",
            "model_key": "",
        }
        app.save_or_update(db, listing)
        fake_tags = type("R", (), {
            "raise_for_status": lambda self: None,
            "json": lambda self: {"models": [{"name": "qwen3.5:4b"}]}
        })()
        fake_result = {
            "item_type": "television", "brand_model_guess": "unknown",
            "identification_basis": "unknown", "title_consistency": "unclear",
            "visible_condition": "good", "visible_damage": [],
            "visible_accessories": [], "visual_confidence": "medium",
            "notes": "A television is visible.", "model": "qwen3.5:4b",
        }
        with patch.object(app.requests, "get", return_value=fake_tags), \
             patch.object(app, "analyze_image", return_value=fake_result):
            stats = app.process_pending_vision(db, {
                "vision_enabled": True, "max_vision_analyses_per_run": 2,
                "allowed_image_hosts": ["bazos.sk", "bazos.cz"],
                "categories": {"televisions": ["television", "tv"], "other": []},
            })
        category = db.execute("SELECT category FROM listings WHERE listing_id='listing-tv'").fetchone()[0]
        self.assertEqual(stats["analysed"], 1)
        self.assertEqual(category, "televisions")
        db.close()

    def test_vision_results_are_saved(self):
        db = sqlite3.connect(":memory:")
        app.ensure_database(db, self.config())
        listing = {
            "listing_id": "listing-vision", "title": "Sony Alpha A6400",
            "description": "Camera", "source": "Bazos SK",
            "url": "https://www.bazos.sk/inzerat/vision", "price": 220.0,
            "currency": "EUR", "price_eur": 220.0, "category": "cameras",
            "tokens": ["sony", "alpha", "a6400"], "published_at": "",
            "photo_url": "https://www.bazos.sk/img/test.jpg",
            "model_key": "sony_alpha_a6400",
        }
        app.save_or_update(db, listing)
        fake_result = {
            "item_type": "camera", "brand_model_guess": "Sony A6400",
            "visible_condition": "worn", "visible_damage": ["scratch"],
            "visible_accessories": ["lens"], "visual_confidence": "medium",
            "notes": "One scratch visible.", "model": "qwen3.5:4b",
            "identification_basis": "visible_logo_and_design",
            "title_consistency": "consistent",
        }
        fake_response = type("R", (), {"raise_for_status": lambda self: None,
                                      "json": lambda self: {"models": [{"name": "qwen3.5:4b"}, {"name": "qwen3.5:2b"}]}})()
        with patch.object(app.requests, "get", return_value=fake_response), \
             patch.object(app, "analyze_image", return_value=fake_result):
            stats = app.process_pending_vision(db, {
                "vision_enabled": True, "max_vision_analyses_per_run": 3,
                "allowed_image_hosts": ["bazos.sk", "bazos.cz"],
            })
        row = db.execute(
            "SELECT vision_brand_model, vision_condition, vision_damage, vision_analyzed_at "
            "FROM listings WHERE listing_id='listing-vision'"
        ).fetchone()
        self.assertEqual(stats["analysed"], 1)
        self.assertEqual(row[0], "Sony A6400")
        self.assertEqual(row[1], "worn")
        self.assertIn("scratch", row[2])
        self.assertTrue(row[3])
        db.close()

if __name__ == "__main__":
    unittest.main()
