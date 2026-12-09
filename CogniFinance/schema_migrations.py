# schema_migrations.py
# For CogniFinance -- small, shared, per-module schema migration runner.
#
# Why this exists: the Investments (and soon Crypto) tables live in the
# same encrypted database as the ledger, and real users' data is already
# in them. Plain "CREATE TABLE IF NOT EXISTS" can never change an
# existing table, so any structural change (dropping a UNIQUE
# constraint, adding a NOT NULL column) needs a versioned, repeatable,
# crash-safe migration instead of an ad-hoc ALTER at startup.
#
# Contract:
#   * Each module owns a name (e.g. "investment") and an ordered list
#     of Migration(version, description, fn). Versions are consecutive
#     integers starting at 2; version 1 is by convention "whatever the
#     module's baseline CREATE-IF-NOT-EXISTS schema produces" (i.e. the
#     schema as it existed before this runner did).
#   * The current version of each module is stored in
#     sql_module_schema_version. A module with no row is either a fresh
#     install or a pre-runner install -- treated identically (the
#     baseline is idempotent), except that an install holding user data
#     gets a backup first.
#   * Each migration runs in its own transaction together with its
#     version bump: it fully applies or not at all. A failure rolls
#     back, raises MigrationError, and leaves the database at the last
#     good version, so it is simply retried on next start.
#   * Before the FIRST pending migration touches a database that
#     already holds user data, an encrypted backup is written via the
#     ledger's own create_encrypted_backup(). If the backup fails, the
#     migration does not run (never migrate without a way back).
#
# No PyQt6, no knowledge of any module's tables: callers pass in the
# migration functions and a probe describing "does this DB hold data we
# must protect".

import glob
import logging
import os
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, List, Optional

logger = logging.getLogger(__name__)

VERSION_TABLE = "sql_module_schema_version"
BACKUP_PREFIX = "pre_migration_"
BACKUPS_TO_KEEP = 5


class MigrationError(RuntimeError):
    """A migration (or its safety backup) failed; the database was left
    at the last successfully applied version."""


@dataclass(frozen=True)
class Migration:
    version: int
    description: str
    # fn(conn, cur): do the work using the supplied connection/cursor.
    # Must NOT commit or roll back -- the runner owns the transaction.
    fn: Callable


def _ensure_version_table(conn, cur):
    cur.execute(f"""
        CREATE TABLE IF NOT EXISTS {VERSION_TABLE} (
            module TEXT PRIMARY KEY,
            version INTEGER NOT NULL,
            updated_at TEXT
        )
    """)
    conn.commit()


def get_version(cur, module: str) -> Optional[int]:
    cur.execute(f"SELECT version FROM {VERSION_TABLE} WHERE module = ?", (module,))
    row = cur.fetchone()
    return int(row[0]) if row else None


def _set_version(cur, module: str, version: int):
    cur.execute(
        f"INSERT INTO {VERSION_TABLE} (module, version, updated_at) VALUES (?, ?, ?) "
        f"ON CONFLICT(module) DO UPDATE SET version = excluded.version, updated_at = excluded.updated_at",
        (module, version, datetime.now().isoformat(timespec="seconds")),
    )


def set_version(cur, module: str, version: int):
    """Public form of the version bump, for one-time data steps that are
    not schema migrations but still need a done-once marker."""
    _set_version(cur, module, version)


def _backup_dir(gl) -> str:
    try:
        from config import BACKUP_DIR  # the same folder the ledger's own backups use
        return str(BACKUP_DIR)
    except Exception:
        return os.path.join(os.path.dirname(os.path.abspath(gl.db_path)), "backups")


def _prune_old_backups(directory: str, module: str):
    pattern = os.path.join(directory, f"{BACKUP_PREFIX}{module}_v*.db")
    # The timestamp is part of the name, so lexical order is chronological.
    # Only files matching our own exact naming pattern are ever touched.
    files = sorted(glob.glob(pattern))
    for old in files[:-BACKUPS_TO_KEEP]:
        try:
            os.remove(old)
        except OSError:
            pass


def _make_backup(gl, module: str, target_version: int) -> str:
    directory = _backup_dir(gl)
    os.makedirs(directory, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    # Explicit path on purpose: create_encrypted_backup()'s default path
    # is the user's regular backup file, which it deletes and rewrites.
    path = os.path.join(directory, f"{BACKUP_PREFIX}{module}_v{target_version}_{stamp}.db")
    ok, msg = gl.create_encrypted_backup(path)
    if not ok:
        raise MigrationError(
            f"Could not create the safety backup required before upgrading the {module} "
            f"data ({msg}). Nothing was changed."
        )
    _prune_old_backups(directory, module)
    return path


def run_migrations(gl, module: str, migrations: List[Migration],
                   has_user_data: Callable[[object], bool]) -> List[int]:
    """Apply every migration newer than the module's stored version.

    `has_user_data(cur)` is evaluated once, BEFORE any pending
    migration runs, and decides whether a backup is taken first (a
    brand-new, empty install has nothing to protect). Returns the list
    of versions applied (empty when already current).
    """
    ordered = sorted(migrations, key=lambda m: m.version)
    versions = [m.version for m in ordered]
    if versions != list(range(2, 2 + len(versions))):
        raise MigrationError(f"Migration versions for '{module}' must be consecutive starting at 2: {versions}")

    conn, cur = gl._connect()
    try:
        _ensure_version_table(conn, cur)
        recorded = get_version(cur, module)
        current = recorded or 1
        pending = [m for m in ordered if m.version > current]
        if not pending:
            if recorded is None:
                _set_version(cur, module, current)
                conn.commit()
            return []
        protect = bool(has_user_data(cur))
    finally:
        conn.close()

    backup_path = None
    if protect:
        backup_path = _make_backup(gl, module, pending[-1].version)
        logger.info(f"{module}: pre-migration backup written to {backup_path}")

    applied: List[int] = []
    for m in pending:
        conn, cur = gl._connect()
        try:
            cur.execute("BEGIN")
            m.fn(conn, cur)
            _set_version(cur, module, m.version)
            conn.commit()
            applied.append(m.version)
            logger.info(f"{module}: applied schema migration v{m.version} ({m.description})")
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            hint = f" A pre-upgrade backup was saved at {backup_path}." if backup_path else ""
            raise MigrationError(
                f"Upgrading the {module} data to schema v{m.version} ({m.description}) failed and "
                f"was rolled back: {e}.{hint}"
            ) from e
        finally:
            conn.close()
    return applied
