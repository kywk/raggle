import psycopg


def test_disposable_database_runs_pg_trgm_migration(db_dsn):
    with psycopg.connect(db_dsn) as connection:
        result = connection.execute("SELECT similarity('dogstack', 'dogstack')").fetchone()
    assert result == (1.0,)
