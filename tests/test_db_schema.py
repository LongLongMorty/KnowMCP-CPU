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


def test_facts_contract_columns_are_added_to_legacy_table():
    connection = sqlite3.connect(":memory:")
    try:
        VECTOR_MIGRATIONS[0](connection)
        VECTOR_MIGRATIONS[2](connection)  # facts table before the contract columns
        connection.execute(
            "INSERT INTO facts (collection, source_path, file_hash, chunk_id, page, "
            "table_index, row_index, row_label, col_index, col_label, value_text, "
            "value_num, unit, indexed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("c", "a.pdf", "h", "chunk", 1, 0, 0, "行", 0, "列", "123", 123.0, None, 0.0),
        )
        connection.commit()

        migrate(connection, "vectors", VECTOR_MIGRATIONS)

        columns = {row[1] for row in connection.execute("PRAGMA table_info(facts)")}
        assert {"table_id", "table_source", "sheet", "table_quality"} <= columns
        row = connection.execute(
            "SELECT value_text, table_id, table_source, sheet, table_quality FROM facts"
        ).fetchone()
        assert row == ("123", None, None, None, None)
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND name = 'ix_facts_table'"
        ).fetchone() is not None
    finally:
        connection.close()


def test_backup_created_before_migration(tmp_path):
    path = tmp_path / "manifest.db"
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA journal_mode=WAL")
    INDEX_MIGRATIONS[0](connection)  # legacy DB: tables present, user_version=0
    connection.execute("INSERT INTO manifest VALUES ('c', 'src/a.md', 'h', 1, 'text', 0, 0, 0)")
    connection.commit()
    connection.close()

    connection = sqlite3.connect(path)
    try:
        migrate(connection, "index state", INDEX_MIGRATIONS, backup_path=path)
        assert connection.execute("PRAGMA user_version").fetchone()[0] == len(INDEX_MIGRATIONS)
    finally:
        connection.close()

    backup = path.with_name(path.name + ".bak")
    assert backup.exists()
    restored = sqlite3.connect(backup)
    try:
        # The backup holds the pre-migration state: old version, data intact.
        assert restored.execute("PRAGMA user_version").fetchone()[0] == 0
        assert restored.execute("SELECT source_path FROM manifest").fetchone()[0] == "src/a.md"
    finally:
        restored.close()


def test_no_backup_for_new_or_current_database(tmp_path):
    path = tmp_path / "vectors.db"
    connection = sqlite3.connect(path)
    try:
        migrate(connection, "vectors", VECTOR_MIGRATIONS, backup_path=path)  # brand new
        migrate(connection, "vectors", VECTOR_MIGRATIONS, backup_path=path)  # already current
    finally:
        connection.close()
    assert not path.with_name(path.name + ".bak").exists()


def test_answer_audit_support_column_is_added_to_legacy_table():
    connection = sqlite3.connect(":memory:")
    try:
        migrate(connection, "index", INDEX_MIGRATIONS[:-1])
        connection.execute(
            "INSERT INTO answer_audits "
            "(id, collection, question, answer, citations, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("old", "c", "q", "a", "[]", "ok", 1.0),
        )
        connection.commit()

        migrate(connection, "index", INDEX_MIGRATIONS)

        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(answer_audits)")
        }
        assert "support" in columns
        assert connection.execute(
            "SELECT support FROM answer_audits WHERE id = 'old'"
        ).fetchone() == (None,)
    finally:
        connection.close()


def test_evidence_ledger_table_and_index_are_created():
    connection = sqlite3.connect(":memory:")
    try:
        migrate(connection, "index", INDEX_MIGRATIONS)
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(evidence_ledger)")
        }
        assert {"scope", "chunk_id", "retrieved_at"} <= columns
        indexes = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            )
        }
        assert "ix_evidence_ledger_scope" in indexes
    finally:
        connection.close()


def test_evidence_ledger_is_added_to_legacy_database():
    connection = sqlite3.connect(":memory:")
    try:
        migrate(connection, "index", INDEX_MIGRATIONS[:-1])
        migrate(connection, "index", INDEX_MIGRATIONS)
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='evidence_ledger'"
        ).fetchone() is not None
    finally:
        connection.close()
