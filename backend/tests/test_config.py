import unittest

from app.config import normalize_database_url


class DatabaseUrlTests(unittest.TestCase):
    def test_railway_postgres_urls_use_psycopg_v3(self):
        self.assertEqual(
            normalize_database_url("postgresql://user:pass@host:5432/db"),
            "postgresql+psycopg://user:pass@host:5432/db",
        )
        self.assertEqual(
            normalize_database_url("postgres://user:pass@host:5432/db"),
            "postgresql+psycopg://user:pass@host:5432/db",
        )

    def test_other_database_urls_are_unchanged(self):
        sqlite_url = "sqlite:///local.db"
        self.assertEqual(normalize_database_url(sqlite_url), sqlite_url)


if __name__ == "__main__":
    unittest.main()
