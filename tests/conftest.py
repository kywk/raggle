import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from secrets import token_urlsafe
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

MIGRATIONS = Path(__file__).resolve().parents[1] / "db" / "migrations"
VERSIONED_SQL = re.compile(r"V([0-9]+(?:[._][0-9]+)*)__.+\.sql")


def apply_migrations(connection: psycopg.Connection, directory: Path = MIGRATIONS) -> None:
    migrations: list[tuple[tuple[int, ...], Path]] = []
    for path in directory.glob("V*__*.sql"):
        match = VERSIONED_SQL.fullmatch(path.name)
        if match is None:
            raise ValueError(f"Invalid migration filename: {path.name}")
        version = tuple(map(int, re.split(r"[._]", match[1])))
        migrations.append((version, path))

    for _, path in sorted(migrations):
        with connection.transaction():
            connection.execute(path.read_text(encoding="utf-8"))


@pytest.fixture
def db_dsn() -> Iterator[str]:
    admin_dsn = os.environ.get("DOGSTACK_TEST_DSN")
    if not admin_dsn:
        pytest.skip("Set DOGSTACK_TEST_DSN to a PostgreSQL maintenance database with CREATEDB access")

    prefix = os.environ.get("DOGSTACK_TEST_DB_PREFIX", "ds-core")
    name = f"{prefix}-{uuid4().hex}"
    identifier = sql.Identifier(name)
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(identifier))
        try:
            dsn = make_conninfo(admin_dsn, dbname=name)
            with psycopg.connect(dsn, autocommit=True) as connection:
                apply_migrations(connection)
            yield dsn
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(identifier))


@pytest.fixture
def role_connection(db_dsn):
    """Provision separate test principals and connect as them without passwords."""
    roles = []
    prefix = os.environ.get("DOGSTACK_TEST_DB_PREFIX", "ds-core")

    @contextmanager
    def connect(group, register):
        name = f"{prefix}-{uuid4().hex}"
        role = sql.Identifier(name)
        with psycopg.connect(db_dsn, autocommit=True) as admin:
            admin.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(role))
            roles.append(role)
            admin.execute(sql.SQL("GRANT {} TO {}").format(sql.Identifier(group), role))
            register(admin, name)
        with psycopg.connect(db_dsn, autocommit=True) as connection:
            connection.execute(sql.SQL("SET SESSION AUTHORIZATION {}").format(role))
            yield connection

    yield connect

    with psycopg.connect(db_dsn, autocommit=True) as admin:
        for role in roles:
            admin.execute(sql.SQL("DROP ROLE {}").format(role))


@pytest.fixture
def role_dsn(db_dsn, role_connection):
    """Provision a short-lived login for clients that open their own connections."""
    @contextmanager
    def login(group, register):
        password = token_urlsafe()

        def enable_login(admin, role):
            register(admin, role)
            admin.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(password),
            ))

        with role_connection(group, enable_login) as connection:
            role = connection.execute("SELECT session_user").fetchone()[0]
            yield make_conninfo(db_dsn, user=role, password=password)

    return login
