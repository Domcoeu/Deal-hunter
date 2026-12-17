import sqlite3
import unittest
from app import ensure_database

class DatabaseMigrationTests(unittest.TestCase):
    def test_old_schema_gets_missing_columns_without_losing_rows(self):
        db = sqlite3.connect(":memory:")
        db.execute("""
            CREATE TABLE listings (
                id INTEGER,
                title TEXT,
                url TEXT,
                price REAL,
                currency TEXT,
                first_seen TEXT,
                score INTEGER
            )
        """)
        db.execute(
            "INSERT INTO listings (id, title, url, price, currency, first_seen, score) "
            "VALUES (1, 'Old camera model', 'https://example.test/1', 100, 'EUR', '2026-01-01', 80)"
        )
        ensure_database(db, {"settings": {"czk_per_eur": 25}})
        columns = {row[1] for row in db.execute("PRAGMA table_info(listings)")}
        self.assertIn("price_eur", columns)
        row = db.execute(
            "SELECT title, price_eur, category, tokens, listing_id FROM listings"
        ).fetchone()
        self.assertEqual(row[0], "Old camera model")
        self.assertEqual(row[1], 100.0)
        self.assertEqual(row[2], "other")
        self.assertTrue(row[3])
        self.assertTrue(row[4])
        db.close()

if __name__ == "__main__":
    unittest.main()
