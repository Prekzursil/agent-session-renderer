"""100%-branch-coverage suite for `llm_anthology.sqlite_readonly` (`UNIFY-1`)."""

from __future__ import annotations

from pathlib import Path
import sqlite3
import struct

import pytest

from llm_anthology import sqlite_readonly


def _create_sample_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("CREATE TABLE session (id TEXT PRIMARY KEY, title TEXT)")
        conn.execute("CREATE TABLE credential (id TEXT, token TEXT)")
        conn.execute("INSERT INTO session VALUES ('s1', 'First Session')")
        conn.execute("INSERT INTO credential VALUES ('c1', 'secret_val')")
        conn.commit()
    finally:
        conn.close()


def _craft_wal_bytes(
    db_bytes: bytes,
    *,
    big_endian: bool = False,
    frames: list[tuple[int, int, bytes, bool, bool]] | None = None,
) -> bytes:
    """Build synthetic SQLite `.db-wal` bytes for deterministic WAL overlay testing.

    Each frame tuple is `(pgno, db_size_after, page_payload, bad_salt, bad_checksum)`.
    """
    magic = sqlite_readonly.WAL_MAGIC_BE if big_endian else sqlite_readonly.WAL_MAGIC_LE
    page_size = sqlite_readonly._db_page_size(db_bytes)
    salt1, salt2 = 0x11223344, 0x55667788
    hdr24 = struct.pack(">IIIIII", magic, 3007000, page_size, 1, salt1, salt2)
    c0, c1 = sqlite_readonly.wal_checksum(hdr24, big_endian, 0, 0)
    out = bytearray(hdr24 + struct.pack(">II", c0, c1))

    for pgno, db_size_after, payload, bad_salt, bad_ck in frames or []:
        f_s1 = salt1 ^ 1 if bad_salt else salt1
        fh8 = struct.pack(">II", pgno, db_size_after)
        c0, c1 = sqlite_readonly.wal_checksum(fh8, big_endian, c0, c1)
        c0, c1 = sqlite_readonly.wal_checksum(payload, big_endian, c0, c1)
        ck0 = c0 ^ 0xFFFF if bad_ck else c0
        out.extend(fh8 + struct.pack(">IIII", f_s1, salt2, ck0, c1) + payload)
    return bytes(out)


def test_identifier_blocklist_and_sql_validator() -> None:
    assert sqlite_readonly.is_blocked_identifier(None) is False
    assert sqlite_readonly.is_blocked_identifier("   ") is False
    assert sqlite_readonly.is_blocked_identifier('""') is False
    assert sqlite_readonly.is_blocked_identifier("credential") is True
    assert sqlite_readonly.is_blocked_identifier('"user_api_key"') is True
    assert sqlite_readonly.is_blocked_identifier("session") is False

    sqlite_readonly.validate_sql_query("SELECT id, 'literal' FROM session;")
    sqlite_readonly.validate_sql_query("PRAGMA table_info(session)")

    with pytest.raises(sqlite_readonly.SecurityError, match="Empty"):
        sqlite_readonly.validate_sql_query("   ")
    with pytest.raises(sqlite_readonly.SecurityError, match="Comment-only"):
        sqlite_readonly.validate_sql_query("-- just a comment\n/* block */")
    with pytest.raises(sqlite_readonly.SecurityError, match="Multi-statement"):
        sqlite_readonly.validate_sql_query("SELECT 1; SELECT 2")
    with pytest.raises(sqlite_readonly.SecurityError, match="Only read-only"):
        sqlite_readonly.validate_sql_query("12345")
    with pytest.raises(sqlite_readonly.SecurityError, match="Only read-only"):
        sqlite_readonly.validate_sql_query("DELETE FROM session")
    with pytest.raises(sqlite_readonly.SecurityError, match="Mutating PRAGMA"):
        sqlite_readonly.validate_sql_query("PRAGMA journal_mode = WAL")
    with pytest.raises(sqlite_readonly.SecurityError, match="blocklisted identifier"):
        sqlite_readonly.validate_sql_query('SELECT * FROM "credential"')
    with pytest.raises(sqlite_readonly.SecurityError, match="blocklisted identifier"):
        sqlite_readonly.validate_sql_query("SELECT * FROM [accounts]")
    with pytest.raises(sqlite_readonly.SecurityError, match="blocklisted identifier"):
        sqlite_readonly.validate_sql_query("SELECT * FROM `oauth`")
    with pytest.raises(sqlite_readonly.SecurityError, match="Mutating SQL keyword"):
        sqlite_readonly.validate_sql_query("WITH x AS (SELECT 1) DROP TABLE session")
    with pytest.raises(sqlite_readonly.SecurityError, match="blocklisted identifier"):
        sqlite_readonly.validate_sql_query("SELECT secret FROM session")


def test_authorizer_callbacks_directly() -> None:
    assert (
        sqlite_readonly._sqlite_authorizer(sqlite3.SQLITE_READ, "credential", "id", "main", None)
        == sqlite3.SQLITE_DENY
    )
    assert (
        sqlite_readonly._sqlite_authorizer(sqlite3.SQLITE_SELECT, None, None, "main", None)
        == sqlite3.SQLITE_OK
    )
    assert (
        sqlite_readonly._sqlite_authorizer(sqlite3.SQLITE_INSERT, "session", None, "main", None)
        == sqlite3.SQLITE_DENY
    )


def test_wal_overlay_edge_cases_and_committed_page_application(tmp_path: Path) -> None:
    db_file = tmp_path / "waltest.db"
    _create_sample_db(db_file)
    base_bytes = db_file.read_bytes()
    psize = sqlite_readonly._db_page_size(base_bytes)

    # 65536 page size branch (`raw == 1` at byte offset 16)
    fake_64k_hdr = base_bytes[:16] + struct.pack(">H", 1) + base_bytes[18:32]
    assert sqlite_readonly._db_page_size(fake_64k_hdr) == 65536

    # Empty, short, bad-magic, and bad-header-checksum WAL buffers
    img, st = sqlite_readonly.apply_wal_overlay(base_bytes, b"")
    assert img == base_bytes and st.wal_present is False

    img, st = sqlite_readonly.apply_wal_overlay(base_bytes, b"short")
    assert img == base_bytes and st.wal_present is True and st.committed_frames_applied == 0

    bad_magic = struct.pack(">IIIIIIII", 0xDEADBEEF, 3007000, psize, 0, 1, 2, 3, 4)
    img, st = sqlite_readonly.apply_wal_overlay(base_bytes, bad_magic)
    assert img == base_bytes and st.committed_frames_applied == 0

    bad_hck = struct.pack(">IIIIIIII", sqlite_readonly.WAL_MAGIC_LE, 3007000, psize, 0, 1, 2, 0, 0)
    img, st = sqlite_readonly.apply_wal_overlay(base_bytes, bad_hck)
    assert img == base_bytes and st.committed_frames_applied == 0

    # Valid multi-frame WAL: commit page extension (pgno=10, db_size_after=10), then commit
    # truncation back to original page count, followed by a corrupt tail frame!
    orig_pages = len(base_bytes) // psize
    page1 = base_bytes[:psize]
    ext_page = b"\xaa" * psize
    wal_ok = _craft_wal_bytes(
        base_bytes,
        big_endian=True,
        frames=[
            (orig_pages + 2, 0, ext_page, False, False),
            (1, orig_pages + 2, page1, False, False),
            (1, orig_pages, page1, False, False),
            (1, orig_pages, page1, False, True),  # bad checksum tail -> rejected
        ],
    )
    merged, st_ok = sqlite_readonly.apply_wal_overlay(base_bytes, wal_ok)
    assert len(merged) == len(base_bytes)
    assert st_ok.committed_frames_applied == 3
    assert st_ok.rejected_tail_frames == 1

    # Bad salt termination branch
    wal_salt = _craft_wal_bytes(
        base_bytes,
        frames=[(1, orig_pages, page1, True, False)],
    )
    _, st_salt = sqlite_readonly.apply_wal_overlay(base_bytes, wal_salt)
    assert st_salt.committed_frames_applied == 0

    # Clean multi-frame WAL that completes the full loop with zero rejected tail frames
    wal_clean = _craft_wal_bytes(
        base_bytes,
        frames=[(1, orig_pages, page1, False, False)],
    )
    _, st_clean = sqlite_readonly.apply_wal_overlay(base_bytes, wal_clean)
    assert st_clean.committed_frames_applied == 1 and st_clean.rejected_tail_frames == 0


def test_query_readonly_sqlite_tier1_and_tier2_uri_and_errors(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        sqlite_readonly.query_readonly_sqlite(tmp_path / "missing.db", "SELECT 1")

    not_db = tmp_path / "junk.db"
    not_db.write_bytes(b"not sqlite bytes at all")
    with pytest.raises(ValueError, match="Not a valid SQLite 3"):
        sqlite_readonly.query_readonly_sqlite(not_db, "SELECT 1")

    db_file = tmp_path / "live.db"
    _create_sample_db(db_file)
    # Write an empty companion `-wal` file to cover the `wal_path.is_file()` true branch
    Path(f"{db_file}-wal").write_bytes(b"")

    rows_t1 = sqlite_readonly.query_readonly_sqlite(
        db_file, "SELECT id, title FROM session WHERE id = ?", ("s1",)
    )
    assert rows_t1 == [{"id": "s1", "title": "First Session"}]
    assert not Path(f"{db_file}-shm").exists()

    # Also cover when no `-wal` file exists
    Path(f"{db_file}-wal").unlink()
    rows_t1_nowal = sqlite_readonly.query_readonly_sqlite(db_file, "SELECT id FROM session")
    assert rows_t1_nowal == [{"id": "s1"}]

    # Tier 2 immutable URI mode (`force_uri_mode=True`)
    rows_t2 = sqlite_readonly.query_readonly_sqlite(
        db_file, "SELECT id, title FROM session", force_uri_mode=True
    )
    assert rows_t2 == [{"id": "s1", "title": "First Session"}]

    # `SELECT *` on a safe table works, while `list_safe_tables` hides `credential`
    assert sqlite_readonly.list_safe_tables(db_file) == ["session"]

    # Verify `_sqlite_immutable_uri` handles POSIX-style leading-slash resolved path branch
    posix_uri = sqlite_readonly._sqlite_immutable_uri(db_file)
    assert "mode=ro&immutable=1" in posix_uri
