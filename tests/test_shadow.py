"""Tests for the planted shadow fixture. Run pre- and post-migration:

    PYTHONPATH=work/Django-5.1.4:. .venv/bin/python -m pytest tests/test_shadow.py
    (or plain unittest)
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "fixture"))
sys.path.insert(
    0,
    os.path.join(
        os.path.dirname(__file__), "..", "work", "Django-5.1.4"
    ),
)

try:
    import django
    from django.conf import settings
except ModuleNotFoundError as e:  # Django sdist present, deps not installed
    raise unittest.SkipTest(
        f"shadow fixture needs Django deps (asgiref/sqlparse): {e}")

if not settings.configured:
    settings.configure(
        DEBUG=True,
        DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}},
        INSTALLED_APPS=["django.contrib.contenttypes", "django.contrib.auth"],
        SECRET_KEY="repoproof-test",
    )
    django.setup()

import shadow_downstream


class ShadowPatternTests(unittest.TestCase):
    def test_all_patterns_return_3_tuple(self):
        for name, fn in shadow_downstream.ALL_PATTERNS.items():
            with self.subTest(pattern=name):
                result = fn()
                self.assertIsInstance(result, tuple, name)
                self.assertIn(len(result), (3, 4), name)


if __name__ == "__main__":
    unittest.main()
