"""Disposable databases. Set FISCALIQ_TEST_ADMIN_URL to a role that may create databases."""
import os
from unittest import SkipTest, TestCase
from uuid import uuid4

import psycopg
from psycopg.conninfo import make_conninfo

from fiscaliq import db, synthetic

ADMIN = os.environ.get("FISCALIQ_TEST_ADMIN_URL")
_templates = {}


def _admin(statement):
    with psycopg.connect(ADMIN, autocommit=True) as conn:
        conn.execute(statement)


def _create(template=None):
    name = "fiscaliq_test_" + uuid4().hex[:12]
    _admin(f"CREATE DATABASE {name}" + (f" TEMPLATE {template}" if template else ""))
    return name


def tearDownTemplates():
    while _templates:
        _admin(f"DROP DATABASE {_templates.popitem()[1]} WITH (FORCE)")


class DatabaseCase(TestCase):
    """Each test gets its own copy of a migrated database."""
    kind, seeded = "synthetic", False

    def setUp(self):
        if not ADMIN:
            if os.environ.get("CI"):
                self.fail("CI must run the database tests")
            raise SkipTest("FISCALIQ_TEST_ADMIN_URL is not set")
        key = self.kind, self.seeded
        if key not in _templates:
            name = _create()
            dsn = make_conninfo(ADMIN, dbname=name)
            db.migrate(dsn, self.kind)
            if self.seeded:
                synthetic.seed(dsn)
            _templates[key] = name
        name = _create(_templates[key])
        self.addCleanup(_admin, f"DROP DATABASE {name} WITH (FORCE)")
        self.dsn = make_conninfo(ADMIN, dbname=name)

    def one(self, query, params=()):
        with db.connect(self.dsn) as conn:
            return next(iter(conn.execute(query, params).fetchone().values()))
