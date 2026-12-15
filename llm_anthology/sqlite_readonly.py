"""Zero-lock read-only SQLite / `.db-wal` reader with hard credential-table blocklist (`UNIFY-1`).

Allows standalone `llm-anthology` (Python >= 3.9, zero network, zero extra dependencies) to read
live SQLite session stores (Cursor `state.vscdb`, OpenCode / CyberStrike `opencode.db` /
`cyberstrike.db`, Antigravity `.db`) without taking OS write locks, without creating `-shm`
files, and while failing closed with `SecurityError` on any query referencing credential,
account, auth, secret, api_key, or oauth identifiers.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import sqlite3
import struct
from typing import Any, Sequence
from urllib.parse import quote

TIER1_MAX_BYTES = 25 * 1024 * 1024  # 25 MB in-memory WAL deserialize threshold
WAL_HEADER_BYTES = 32
WAL_FRAME_HEADER_BYTES = 24
WAL_MAGIC_LE = 0x377F0682
WAL_MAGIC_BE = 0x377F0683
SQLITE_HEADER_MAGIC = b"SQLite format 3\x00"

BLOCKED_IDENTIFIERS: frozenset[str] = frozenset(
    {
        "credential",
        "credentials",
        "account",
        "accounts",
        "control_account",
        "account_state",
        "auth",
        "secret",
        "secrets",
        "api_key",
        "api_keys",
        "oauth",
    }
)

_BLOCKED_SUFFIXES: tuple[str, ...] = (
    "_credential",
    "_credentials",
    "_secret",
    "_secrets",
    "_api_key",
    "_api_keys",
    "_oauth",
)

_WRITE_KEYWORDS: frozenset[str] = frozenset(
    {
        "insert",
        "update",
        "delete",
        "drop",
        "alter",
        "create",
        "replace",
        "attach",
        "detach",
        "vacuum",
        "reindex",
    }
)

_SQL_COMMENT_RE = re.compile(r"--[^\r\n]*|/\*[\s\S]*?\*/")
_SQL_TOKEN_RE = re.compile(
    r"`([^`]*)`|\"([^\"]*)\"|\[([^\]]*)\]|'((?:''|[^'])*)'|\b([A-Za-z_][A-Za-z0-9_]*)\b"
)


class SecurityError(PermissionError):
    """Raised when a query attempts to read a blocklisted credential/auth table or mutate state."""


@dataclass(frozen=True)
class WalOverlayStats:
    """Diagnostic counters from applying committed `.db-wal` frames in memory."""

    wal_present: bool
    wal_bytes: int
    total_frames_scanned: int
    committed_frames_applied: int
    rejected_tail_frames: int


def is_blocked_identifier(name: str | None) -> bool:
    """Return True if a SQL table or column identifier matches the hard credential blocklist."""
    if not name:
        return False
    low = name.strip().strip("`\"[]'").lower()
    if not low:
        return False
    if low in BLOCKED_IDENTIFIERS:
        return True
    return any(low.endswith(sfx) for sfx in _BLOCKED_SUFFIXES)


def _check_sql_tokens(core: str) -> None:
    for match in _SQL_TOKEN_RE.finditer(core):
        quoted_or_lit = (
            match.group(1)
            if match.group(1) is not None
            else (
                match.group(2)
                if match.group(2) is not None
                else (match.group(3) if match.group(3) is not None else match.group(4))
            )
        )
        bare_word = match.group(5)
        if quoted_or_lit is not None and is_blocked_identifier(quoted_or_lit):
            raise SecurityError(f"Access to blocklisted identifier {quoted_or_lit!r} is forbidden")
        if bare_word is not None:
            low = bare_word.lower()
            if low in _WRITE_KEYWORDS:
                raise SecurityError(f"Mutating SQL keyword {bare_word!r} is forbidden")
            if is_blocked_identifier(low):
                raise SecurityError(f"Access to blocklisted identifier {bare_word!r} is forbidden")


def validate_sql_query(sql: str) -> None:
    """Fail-closed static SQL validator allowing single read-only SELECT/WITH/EXPLAIN/PRAGMA."""
    if not sql.strip():
        raise SecurityError("Empty SQL query rejected")
    stripped = _SQL_COMMENT_RE.sub(" ", sql).strip()
    if not stripped:
        raise SecurityError("Comment-only SQL query rejected")
    core = stripped[:-1].strip() if stripped.endswith(";") else stripped
    if ";" in core:
        raise SecurityError("Multi-statement SQL queries are forbidden")
    first_match = re.match(r"^([A-Za-z_]+)\b", core)
    first_kw = first_match.group(1).lower() if first_match is not None else ""
    if first_kw not in ("select", "with", "explain", "pragma"):
        raise SecurityError(
            f"Only read-only SELECT/WITH/EXPLAIN queries are permitted, got {first_kw!r}"
        )
    if first_kw == "pragma" and "=" in core:
        raise SecurityError("Mutating PRAGMA assignment is forbidden")
    _check_sql_tokens(core)


def _sqlite_authorizer(
    action: int,
    arg1: str | None,
    arg2: str | None,
    dbname: str | None,
    source: str | None,
) -> int:
    """C-level SQLite statement authorizer enforcing read-only + credential blocklist."""
    del dbname
    if is_blocked_identifier(arg1) or is_blocked_identifier(arg2) or is_blocked_identifier(source):
        return sqlite3.SQLITE_DENY
    if action in (
        sqlite3.SQLITE_SELECT,
        sqlite3.SQLITE_READ,
        sqlite3.SQLITE_FUNCTION,
        sqlite3.SQLITE_PRAGMA,
    ):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def wal_checksum(data: bytes, big_endian: bool, s0: int = 0, s1: int = 0) -> tuple[int, int]:
    """Compute SQLite WAL cumulative 32-bit word pair checksum over an 8-byte-aligned buffer."""
    fmt = ">II" if big_endian else "<II"
    for offset in range(0, len(data), 8):
        w0, w1 = struct.unpack_from(fmt, data, offset)
        s0 = (s0 + w0 + s1) & 0xFFFFFFFF
        s1 = (s1 + w1 + s0) & 0xFFFFFFFF
    return s0, s1


def _db_page_size(db_bytes: bytes) -> int:
    raw = struct.unpack_from(">H", db_bytes, 16)[0]
    return 65536 if raw == 1 else raw


def apply_wal_overlay(db_bytes: bytes, wal_bytes: bytes) -> tuple[bytes, WalOverlayStats]:
    """Overlay checksum-verified committed `.db-wal` transactions onto an in-memory DB buffer."""
    if not wal_bytes:
        return db_bytes, WalOverlayStats(False, 0, 0, 0, 0)
    if len(wal_bytes) < WAL_HEADER_BYTES:
        return db_bytes, WalOverlayStats(True, len(wal_bytes), 0, 0, 0)

    magic, _ver, page_size, _ckpt, salt1, salt2, h_ck1, h_ck2 = struct.unpack_from(
        ">IIIIIIII", wal_bytes, 0
    )
    if magic not in (WAL_MAGIC_LE, WAL_MAGIC_BE) or page_size == 0 or (page_size & 7) != 0:
        return db_bytes, WalOverlayStats(True, len(wal_bytes), 0, 0, 0)

    big_endian = magic == WAL_MAGIC_BE
    c0, c1 = wal_checksum(wal_bytes[:24], big_endian, 0, 0)
    if (c0, c1) != (h_ck1, h_ck2) or page_size != _db_page_size(db_bytes):
        return db_bytes, WalOverlayStats(True, len(wal_bytes), 0, 0, 0)

    image = bytearray(db_bytes)
    frame_stride = WAL_FRAME_HEADER_BYTES + page_size
    total_frames = (len(wal_bytes) - WAL_HEADER_BYTES) // frame_stride
    pending: list[tuple[int, bytes]] = []
    committed = 0
    scanned = 0

    for idx in range(total_frames):
        pos = WAL_HEADER_BYTES + idx * frame_stride
        f_hdr = wal_bytes[pos : pos + WAL_FRAME_HEADER_BYTES]
        f_page = wal_bytes[pos + WAL_FRAME_HEADER_BYTES : pos + frame_stride]
        pgno, db_size_after, f_salt1, f_salt2, f_ck1, f_ck2 = struct.unpack_from(
            ">IIIIII", f_hdr, 0
        )
        scanned += 1
        if f_salt1 != salt1 or f_salt2 != salt2 or pgno == 0:
            break
        c0, c1 = wal_checksum(f_hdr[:8], big_endian, c0, c1)
        c0, c1 = wal_checksum(f_page, big_endian, c0, c1)
        if (c0, c1) != (f_ck1, f_ck2):
            break
        pending.append((pgno, f_page))
        if db_size_after > 0:
            for p_no, p_bytes in pending:
                end_off = p_no * page_size
                if end_off > len(image):
                    image.extend(b"\x00" * (end_off - len(image)))
                image[(p_no - 1) * page_size : end_off] = p_bytes
            target_len = db_size_after * page_size
            if len(image) > target_len:
                del image[target_len:]
            committed += len(pending)
            pending.clear()

    rejected = total_frames - committed
    return bytes(image), WalOverlayStats(True, len(wal_bytes), scanned, committed, rejected)


def _sqlite_immutable_uri(path: Path) -> str:
    posix = path.resolve().as_posix()
    encoded = quote(posix, safe="/:")
    prefix = "file:///" if not encoded.startswith("/") else "file://"
    return f"{prefix}{encoded}?mode=ro&immutable=1"


def query_readonly_sqlite(
    db_path: str | Path,
    sql: str,
    params: Sequence[Any] = (),
    *,
    tier1_max_bytes: int = TIER1_MAX_BYTES,
    force_uri_mode: bool = False,
) -> list[dict[str, Any]]:
    """Execute a read-only, blocklist-checked SQL query against `db_path` with zero write locks."""
    validate_sql_query(sql)
    target = Path(db_path)
    if not target.is_file():
        raise FileNotFoundError(f"SQLite file not found: {target}")
    with target.open("rb") as fh:
        magic = fh.read(16)
    if magic != SQLITE_HEADER_MAGIC:
        raise ValueError(f"Not a valid SQLite 3 database: {target}")

    size = target.stat().st_size
    deserialize_fn = getattr(sqlite3.Connection, "deserialize", None)
    use_tier1 = (not force_uri_mode) and (size <= tier1_max_bytes) and callable(deserialize_fn)

    if use_tier1:
        db_bytes = target.read_bytes()
        wal_path = Path(f"{target}-wal")
        wal_bytes = wal_path.read_bytes() if wal_path.is_file() else b""
        merged_bytes, _stats = apply_wal_overlay(db_bytes, wal_bytes)
        conn = sqlite3.connect(":memory:")
        try:
            getattr(conn, "deserialize")(merged_bytes)
            conn.row_factory = sqlite3.Row
            conn.set_authorizer(_sqlite_authorizer)
            cur = conn.execute(sql, tuple(params))
            return [dict(row) for row in cur.fetchall()]
        finally:
            conn.close()

    conn = sqlite3.connect(_sqlite_immutable_uri(target), uri=True)
    try:
        conn.row_factory = sqlite3.Row
        conn.set_authorizer(_sqlite_authorizer)
        cur = conn.execute(sql, tuple(params))
        return [dict(row) for row in cur.fetchall()]
    finally:
        conn.close()


def list_safe_tables(db_path: str | Path) -> list[str]:
    """List non-blocklisted user tables present in `db_path`."""
    rows = query_readonly_sqlite(
        db_path, "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
    )
    return [
        str(r["name"])
        for r in rows
        if isinstance(r.get("name"), str) and not is_blocked_identifier(str(r["name"]))
    ]
