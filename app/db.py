"""SQLite-Persistenz."""
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Iterator

from .config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    name               TEXT NOT NULL DEFAULT '',
    legal_name         TEXT NOT NULL DEFAULT '',
    domain             TEXT UNIQUE,
    website            TEXT NOT NULL DEFAULT '',
    description        TEXT NOT NULL DEFAULT '',
    street             TEXT NOT NULL DEFAULT '',
    zip                TEXT NOT NULL DEFAULT '',
    city               TEXT NOT NULL DEFAULT '',
    country            TEXT NOT NULL DEFAULT '',
    vat_id             TEXT NOT NULL DEFAULT '',
    register           TEXT NOT NULL DEFAULT '',
    managing_directors TEXT NOT NULL DEFAULT '',
    phone              TEXT NOT NULL DEFAULT '',
    email              TEXT NOT NULL DEFAULT '',
    impressum_url      TEXT NOT NULL DEFAULT '',
    notes              TEXT NOT NULL DEFAULT '',
    -- Felder, die automatisch befüllt wurden (kommagetrennt). Von Hand geänderte Felder
    -- fliegen raus und werden bei einer neuen Recherche nie überschrieben.
    ai_fields          TEXT NOT NULL DEFAULT '',
    enrich_status      TEXT NOT NULL DEFAULT 'idle'
                       CHECK (enrich_status IN ('idle', 'pending', 'running', 'done', 'failed')),
    enrich_note        TEXT NOT NULL DEFAULT '',
    enrich_attempts    INTEGER NOT NULL DEFAULT 0,
    enrich_next_at     TEXT,
    enriched_at        TEXT,
    created_at         TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at         TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS contacts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL DEFAULT '',
    email       TEXT NOT NULL DEFAULT '',
    phone       TEXT NOT NULL DEFAULT '',
    position    TEXT NOT NULL DEFAULT '',
    company_id  INTEGER REFERENCES companies(id) ON DELETE SET NULL,
    tags        TEXT NOT NULL DEFAULT '',
    notes       TEXT NOT NULL DEFAULT '',
    source      TEXT NOT NULL DEFAULT 'manual',
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS contacts_email ON contacts(email) WHERE email <> '';
CREATE INDEX IF NOT EXISTS contacts_company ON contacts(company_id);

CREATE TABLE IF NOT EXISTS activities (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    contact_id  INTEGER NOT NULL REFERENCES contacts(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL CHECK (kind IN ('email', 'note')),
    subject     TEXT NOT NULL DEFAULT '',
    summary     TEXT NOT NULL DEFAULT '',
    body        TEXT NOT NULL DEFAULT '',
    occurred_at TEXT NOT NULL DEFAULT (datetime('now')),
    message_id  TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS activities_message
    ON activities(contact_id, message_id) WHERE message_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS activities_contact ON activities(contact_id, occurred_at);

CREATE TABLE IF NOT EXISTS inbound_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    received_at TEXT NOT NULL DEFAULT (datetime('now')),
    source      TEXT NOT NULL,
    message_id  TEXT,
    sender      TEXT NOT NULL DEFAULT '',
    subject     TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL CHECK (status IN ('ok', 'rejected', 'error')),
    detail      TEXT NOT NULL DEFAULT '',
    contact_id  INTEGER REFERENCES contacts(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS inbound_message ON inbound_log(message_id);

CREATE TABLE IF NOT EXISTS ai_usage (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at        TEXT NOT NULL DEFAULT (datetime('now')),
    purpose           TEXT NOT NULL,
    model             TEXT NOT NULL DEFAULT '',
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cost              REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS state (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
"""

CONTACT_FIELDS = ("name", "email", "phone", "position", "company_id", "tags", "notes", "source")
COMPANY_FIELDS = (
    "name", "legal_name", "domain", "website", "description", "street", "zip", "city", "country",
    "vat_id", "register", "managing_directors", "phone", "email", "impressum_url", "notes",
    "ai_fields", "enrich_status", "enrich_note", "enrich_attempts", "enrich_next_at", "enriched_at",
)


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def to_utc_text(dt: datetime | None) -> str:
    if dt is None:
        return now_utc()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(settings.db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    os.makedirs(settings.data_dir, exist_ok=True)
    with get_db() as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        # Nach einem Absturz hängengebliebene Recherchen erneut einplanen
        conn.execute("UPDATE companies SET enrich_status = 'pending' WHERE enrich_status = 'running'")


def _update(conn: sqlite3.Connection, table: str, allowed: tuple[str, ...], row_id: int, fields: dict) -> None:
    fields = {k: v for k, v in fields.items() if k in allowed}
    if not fields:
        return
    cols = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(
        f"UPDATE {table} SET {cols}, updated_at = datetime('now') WHERE id = ?",
        [*fields.values(), row_id],
    )


# --- Kontakte -----------------------------------------------------------------

def list_contacts(q: str = "", tag: str = "", company_id: int | None = None) -> list[sqlite3.Row]:
    sql = """
        SELECT c.*, co.name AS company_name, co.legal_name AS company_legal_name,
               co.domain AS company_domain,
               (SELECT MAX(occurred_at) FROM activities a WHERE a.contact_id = c.id) AS last_activity
        FROM contacts c LEFT JOIN companies co ON co.id = c.company_id
        WHERE 1 = 1
    """
    params: list = []
    if q:
        like = f"%{q.strip()}%"
        sql += """ AND (c.name LIKE ? OR c.email LIKE ? OR c.phone LIKE ? OR c.tags LIKE ?
                   OR c.notes LIKE ? OR co.name LIKE ? OR co.legal_name LIKE ? OR co.domain LIKE ?
                   OR EXISTS (SELECT 1 FROM activities a WHERE a.contact_id = c.id
                              AND (a.subject LIKE ? OR a.summary LIKE ?)))"""
        params += [like] * 10
    if tag:
        sql += " AND (',' || REPLACE(LOWER(c.tags), ', ', ',') || ',') LIKE ?"
        params.append(f"%,{tag.strip().lower()},%")
    if company_id is not None:
        sql += " AND c.company_id = ?"
        params.append(company_id)
    sql += " ORDER BY COALESCE(last_activity, c.created_at) DESC, c.id DESC"
    with get_db() as conn:
        return conn.execute(sql, params).fetchall()


def get_contact(contact_id: int) -> sqlite3.Row | None:
    with get_db() as conn:
        return conn.execute("SELECT * FROM contacts WHERE id = ?", (contact_id,)).fetchone()


def get_contact_by_email(email: str) -> sqlite3.Row | None:
    if not email:
        return None
    with get_db() as conn:
        return conn.execute(
            "SELECT * FROM contacts WHERE email = ?", (email.strip().lower(),)
        ).fetchone()


def create_contact(**fields) -> int:
    fields = {k: v for k, v in fields.items() if k in CONTACT_FIELDS}
    fields["email"] = (fields.get("email") or "").strip().lower()
    cols = ", ".join(fields)
    marks = ", ".join("?" for _ in fields)
    with get_db() as conn:
        cur = conn.execute(f"INSERT INTO contacts ({cols}) VALUES ({marks})", list(fields.values()))
        return cur.lastrowid


def update_contact(contact_id: int, **fields) -> None:
    if "email" in fields:
        fields["email"] = (fields["email"] or "").strip().lower()
    with get_db() as conn:
        _update(conn, "contacts", CONTACT_FIELDS, contact_id, fields)


def delete_contact(contact_id: int) -> None:
    with get_db() as conn:
        conn.execute("DELETE FROM contacts WHERE id = ?", (contact_id,))


def all_tags() -> list[str]:
    with get_db() as conn:
        rows = conn.execute("SELECT tags FROM contacts WHERE tags <> ''").fetchall()
    seen: dict[str, str] = {}
    for r in rows:
        for t in r["tags"].split(","):
            t = t.strip()
            if t and t.lower() not in seen:
                seen[t.lower()] = t
    return sorted(seen.values(), key=str.lower)


# --- Firmen -------------------------------------------------------------------

def list_companies(q: str = "") -> list[sqlite3.Row]:
    sql = """
        SELECT co.*, (SELECT COUNT(*) FROM contacts c WHERE c.company_id = co.id) AS contact_count
        FROM companies co WHERE 1 = 1
    """
    params: list = []
    if q:
        like = f"%{q.strip()}%"
        sql += " AND (co.name LIKE ? OR co.legal_name LIKE ? OR co.domain LIKE ? OR co.city LIKE ?)"
        params += [like] * 4
    sql += " ORDER BY LOWER(COALESCE(NULLIF(co.name, ''), NULLIF(co.legal_name, ''), co.domain))"
    with get_db() as conn:
        return conn.execute(sql, params).fetchall()


def get_company(company_id: int | None) -> sqlite3.Row | None:
    if not company_id:
        return None
    with get_db() as conn:
        return conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()


def get_company_by_domain(domain: str) -> sqlite3.Row | None:
    if not domain:
        return None
    with get_db() as conn:
        return conn.execute("SELECT * FROM companies WHERE domain = ?", (domain.lower(),)).fetchone()


def get_company_by_name(name: str) -> sqlite3.Row | None:
    name = (name or "").strip()
    if not name:
        return None
    with get_db() as conn:
        return conn.execute(
            "SELECT * FROM companies WHERE LOWER(name) = LOWER(?) OR LOWER(legal_name) = LOWER(?) "
            "ORDER BY id LIMIT 1",
            (name, name),
        ).fetchone()


def create_company(**fields) -> int:
    fields = {k: v for k, v in fields.items() if k in COMPANY_FIELDS}
    if not fields.get("domain"):
        fields["domain"] = None
    cols = ", ".join(fields)
    marks = ", ".join("?" for _ in fields)
    with get_db() as conn:
        cur = conn.execute(f"INSERT INTO companies ({cols}) VALUES ({marks})", list(fields.values()))
        return cur.lastrowid


def update_company(company_id: int, **fields) -> None:
    if "domain" in fields and not fields["domain"]:
        fields["domain"] = None
    with get_db() as conn:
        _update(conn, "companies", COMPANY_FIELDS, company_id, fields)


def delete_company(company_id: int) -> None:
    with get_db() as conn:
        conn.execute("DELETE FROM companies WHERE id = ?", (company_id,))


def queue_enrichment(company_id: int) -> None:
    with get_db() as conn:
        conn.execute(
            "UPDATE companies SET enrich_status = 'pending', enrich_attempts = 0, enrich_next_at = NULL, "
            "enrich_note = '' WHERE id = ? AND enrich_status <> 'running'",
            (company_id,),
        )


def claim_enrichment() -> int | None:
    """Nächste fällige Recherche atomar auf 'running' setzen."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT id FROM companies WHERE enrich_status = 'pending' "
            "AND (enrich_next_at IS NULL OR enrich_next_at <= ?) ORDER BY updated_at LIMIT 1",
            (now_utc(),),
        ).fetchone()
        if not row:
            return None
        cur = conn.execute(
            "UPDATE companies SET enrich_status = 'running', enrich_attempts = enrich_attempts + 1 "
            "WHERE id = ? AND enrich_status = 'pending'",
            (row["id"],),
        )
        return row["id"] if cur.rowcount else None


def finish_enrichment(company_id: int, status: str, note: str, retry_in_minutes: int | None = None) -> None:
    next_at = None
    if retry_in_minutes is not None:
        next_at = (datetime.now(timezone.utc) + timedelta(minutes=retry_in_minutes)).strftime("%Y-%m-%d %H:%M:%S")
        status = "pending"
    with get_db() as conn:
        conn.execute(
            "UPDATE companies SET enrich_status = ?, enrich_note = ?, enrich_next_at = ?, "
            "enriched_at = CASE WHEN ? = 'done' THEN datetime('now') ELSE enriched_at END WHERE id = ?",
            (status, note[:500], next_at, status, company_id),
        )


def enrichment_counts() -> dict[str, int]:
    with get_db() as conn:
        rows = conn.execute("SELECT enrich_status, COUNT(*) AS n FROM companies GROUP BY enrich_status").fetchall()
    return {r["enrich_status"]: r["n"] for r in rows}


# --- Verlauf ------------------------------------------------------------------

def add_activity(contact_id: int, kind: str, subject: str = "", summary: str = "", body: str = "",
                 occurred_at: str | None = None, message_id: str | None = None) -> int | None:
    with get_db() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO activities (contact_id, kind, subject, summary, body, occurred_at, message_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (contact_id, kind, subject, summary, body, occurred_at or now_utc(), message_id or None),
        )
        conn.execute("UPDATE contacts SET updated_at = datetime('now') WHERE id = ?", (contact_id,))
        return cur.lastrowid if cur.rowcount else None


def list_activities(contact_id: int) -> list[sqlite3.Row]:
    with get_db() as conn:
        return conn.execute(
            "SELECT * FROM activities WHERE contact_id = ? ORDER BY occurred_at DESC, id DESC", (contact_id,)
        ).fetchall()


def get_activity(activity_id: int) -> sqlite3.Row | None:
    with get_db() as conn:
        return conn.execute("SELECT * FROM activities WHERE id = ?", (activity_id,)).fetchone()


def delete_activity(activity_id: int) -> None:
    with get_db() as conn:
        conn.execute("DELETE FROM activities WHERE id = ?", (activity_id,))


# --- Eingangsprotokoll, KI-Kosten, Status ---------------------------------------

def inbound_seen(message_id: str) -> bool:
    if not message_id:
        return False
    with get_db() as conn:
        # Wurde der Kontakt inzwischen gelöscht (contact_id NULL), darf die Mail erneut rein
        return conn.execute(
            "SELECT 1 FROM inbound_log WHERE message_id = ? AND status = 'ok' AND contact_id IS NOT NULL",
            (message_id,),
        ).fetchone() is not None


def log_inbound(source: str, message_id: str, sender: str, subject: str, status: str,
                detail: str = "", contact_id: int | None = None) -> None:
    with get_db() as conn:
        conn.execute(
            "INSERT INTO inbound_log (source, message_id, sender, subject, status, detail, contact_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (source, message_id or None, sender[:200], subject[:300], status, detail[:1000], contact_id),
        )
        # Protokoll klein halten
        conn.execute(
            "DELETE FROM inbound_log WHERE id NOT IN (SELECT id FROM inbound_log ORDER BY id DESC LIMIT 500)"
        )


def list_inbound(limit: int = 50) -> list[sqlite3.Row]:
    with get_db() as conn:
        return conn.execute("SELECT * FROM inbound_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()


def record_usage(purpose: str, model: str, prompt_tokens: int, completion_tokens: int, cost: float) -> None:
    with get_db() as conn:
        conn.execute(
            "INSERT INTO ai_usage (purpose, model, prompt_tokens, completion_tokens, cost) VALUES (?, ?, ?, ?, ?)",
            (purpose, model, prompt_tokens, completion_tokens, cost),
        )


def usage_summary(days: int = 30) -> sqlite3.Row:
    with get_db() as conn:
        return conn.execute(
            "SELECT COUNT(*) AS calls, COALESCE(SUM(cost), 0) AS cost, "
            "COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS tokens "
            "FROM ai_usage WHERE created_at >= datetime('now', ?)",
            (f"-{int(days)} days",),
        ).fetchone()


def get_state(key: str, default: str = "") -> str:
    with get_db() as conn:
        row = conn.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_state(key: str, value: str) -> None:
    with get_db() as conn:
        conn.execute(
            "INSERT INTO state (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def has_data() -> bool:
    """Gibt es schon Kontakte, Firmen oder Eingänge? (bestehende Installation)"""
    with get_db() as conn:
        row = conn.execute(
            "SELECT EXISTS(SELECT 1 FROM contacts) OR EXISTS(SELECT 1 FROM companies) "
            "OR EXISTS(SELECT 1 FROM inbound_log) AS used"
        ).fetchone()
    return bool(row["used"])
