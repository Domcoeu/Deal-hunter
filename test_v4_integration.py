import sqlite3
import unittest
from unittest.mock import patch

import app

class V4IntegrationTests(unittest.TestCase):
    def config(self):
        return {
            "settings": {"czk_per_eur": 25.0},
            "categories": {"cameras": ["fotoaparat", "sony alpha"], "other": []},
        }

    def test_model_key_normalizes_family_words(self):
        self.assertEqual(app.model_key_from_text("Sony Alpha A6400 fotoaparat"), "sony_a6400")
        self.assertEqual(app.model_key_from_text("Sony A6400 body"), "sony_a6400")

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
            "notes": "One scratch visible.", "model": "test-moondream",
        }
        fake_response = type("R", (), {"raise_for_status": lambda self: None,
                                      "json": lambda self: {"models": [{"name": "moondream:1.8b-v2-q2_K"}]}})()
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
