import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from knowmcp.db_schema import (
    EMBEDDING_MIGRATIONS,
    INDEX_MIGRATIONS,
    OCR_MIGRATIONS,
    VECTOR_MIGRATIONS,
    SchemaVersionError,
    migrate,
)


@pytest.mark.parametrize(
    "steps", [INDEX_MIGRATIONS, VECTOR_MIGRATIONS, EMBEDDING_MIGRATIONS, OCR_MIGRATIONS]
)
def test_new_legacy_and_repeat(steps):
    connection = sqlite3.connect(":memory:")
    try:
        # Simulate an unversioned database with its baseline already present.
        steps[0](connection)
        connection.commit()
        migrate(connection, "test", steps)
        assert connection.execute("PRAGMA user_version").fetchone()[0] == len(steps)
        before = connection.execute("SELECT sql FROM sqlite_master ORDER BY name").fetchall()
        migrate(connection, "test", steps)
        assert (
            connection.execute("SELECT sql FROM sqlite_master ORDER BY name").fetchall() == before
        )
    finally:
        connection.close()


def test_failure_rolls_back_schema_data_and_version():
    connection = sqlite3.connect(":memory:")

    def first(c):
        c.execute("CREATE TABLE example (value TEXT)")
        c.execute("INSERT INTO example VALUES ('kept')")

    migrate(connection, "test", [first])

    def broken(c):
        c.execute("ALTER TABLE example ADD COLUMN extra TEXT")
        c.execute("DELETE FROM example")
        raise ValueError("failure")

    with pytest.raises(ValueError, match="failure"):
        migrate(connection, "test", [first, broken])
    assert connection.execute("PRAGMA user_version").fetchone()[0] == 1
    assert connection.execute("SELECT * FROM example").fetchall() == [("kept",)]
    connection.close()


def test_future_schema_is_untouched():
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA user_version=99")
    with pytest.raises(SchemaVersionError, match="99"):
        migrate(connection, "vectors", VECTOR_MIGRATIONS)
    assert connection.execute("PRAGMA user_version").fetchone()[0] == 99
    assert connection.execute("SELECT name FROM sqlite_master").fetchall() == []
    connection.close()


def test_concurrent_startup(tmp_path):
    path = tmp_path / "shared.db"

    def start(_):
        connection = sqlite3.connect(path)
        try:
            migrate(connection, "index", INDEX_MIGRATIONS)
            return connection.execute("PRAGMA user_version").fetchone()[0]
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(start, range(4))) == [len(INDEX_MIGRATIONS)] * 4


def test_legacy_vector_rows_survive():
    connection = sqlite3.connect(":memory:")
    VECTOR_MIGRATIONS[0](connection)
    connection.execute("INSERT INTO collections VALUES ('legacy', 2, 0, 0)")
    connection.execute(
        "INSERT INTO chunks VALUES (1, 'id', 'legacy', 'a', 'a', 'text', 0, 'h', 'body', '{}', X'0000', NULL)"
    )
    connection.commit()
    migrate(connection, "vectors", VECTOR_MIGRATIONS)
    assert connection.execute(
        "SELECT text, dense, modified_at, indexed_at FROM chunks"
    ).fetchone() == ("body", b"\x00\x00", None, None)
    connection.close()
