"""IMAP-Postfach abrufen.

Zwei Betriebsarten:
- Eigenes CRM-Postfach: alle ungelesenen Mails (bzw. mit IMAP_MOVE_TO alle Mails) im Ordner.
- Sammelpostfach (IMAP_RECIPIENT gesetzt): nur Mails an diese Adresse. Fortschritt wird über
  die IMAP-UID gemerkt, der Gelesen-Status spielt keine Rolle. Andere Mails bleiben unberührt.
"""
import imaplib
import logging
import re
import ssl
from datetime import date, timedelta
from typing import Callable

from . import db
from .config import settings
from .i18n import tr

log = logging.getLogger("crm.imap")
MAX_PER_POLL = 50
FIRST_RUN_DAYS = 7
# Ein eigenes CRM-Postfach hat nie so viele offene Mails. Mehr deutet auf ein normales
# Postfach ohne IMAP_RECIPIENT hin – dann lieber gar nichts anfassen.
SAFETY_LIMIT = 25
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _connect() -> imaplib.IMAP4:
    ctx = ssl.create_default_context()
    if settings.imap_security == "ssl":
        return imaplib.IMAP4_SSL(settings.imap_host, settings.imap_port, ssl_context=ctx, timeout=30)
    conn = imaplib.IMAP4(settings.imap_host, settings.imap_port, timeout=30)
    if settings.imap_security == "starttls":
        conn.starttls(ssl_context=ctx)
    return conn


def recipient_criteria(address: str) -> str:
    """Mails an diese Adresse – im Kopf (An/Cc) oder als Zustelladresse (für BCC)."""
    q = _quote(address)
    return (f"OR OR TO {q} CC {q} "
            f"OR HEADER Delivered-To {q} OR HEADER X-Original-To {q} HEADER Envelope-To {q}")


def _imap_date(day: date) -> str:
    return f"{day.day:02d}-{MONTHS[day.month - 1]}-{day.year}"


def _search(conn: imaplib.IMAP4, criteria: str) -> list[int]:
    typ, data = conn.uid("SEARCH", None, criteria)
    if typ != "OK":
        raise RuntimeError(tr("Suche im Postfach fehlgeschlagen", "Mailbox search failed") + f": {data}")
    return sorted(int(u) for u in (data[0] or b"").split())


LIST_RE = re.compile(rb'^\((?P<flags>[^)]*)\) (?P<delim>"(?:[^"\\]|\\.)*"|NIL) (?P<name>.+)$')


def _list_folders(conn: imaplib.IMAP4) -> tuple[set[str], str]:
    """Vorhandene Ordner und Trennzeichen (z. B. "." bei INBOX.CRM)."""
    typ, data = conn.list()
    names: set[str] = set()
    delim = "."
    if typ != "OK":
        return names, delim
    for item in data or []:
        if isinstance(item, tuple):  # Ordnername als Literal
            item = item[0].rsplit(b" ", 1)[0] + b' "' + item[1] + b'"'
        m = LIST_RE.match(item or b"")
        if not m:
            continue
        if m["delim"] != b"NIL":
            delim = m["delim"].strip(b'"').decode() or delim
        name = m["name"].strip()
        if name.startswith(b'"') and name.endswith(b'"'):
            name = name[1:-1].replace(b'\\"', b'"').replace(b"\\\\", b"\\")
        names.add(name.decode("ascii", errors="replace"))
    return names, delim


def _personal_prefix(conn: imaplib.IMAP4) -> str:
    try:
        typ, data = conn.namespace()
    except imaplib.IMAP4.error:
        return ""
    if typ != "OK" or not data or not data[0]:
        return ""
    m = re.match(rb'\(\("([^"]*)"', data[0])
    return m.group(1).decode() if m else ""


def resolve_target_folder(conn: imaplib.IMAP4, name: str) -> str:
    """Zielordner finden oder anlegen – auch bei Servern, die "INBOX.CRM" statt "CRM" verlangen.

    Klappt beides nicht, wird abgebrochen, bevor irgendeine Mail angefasst wird.
    """
    names, delim = _list_folders(conn)
    existing = {n.lower(): n for n in names}
    prefix = _personal_prefix(conn)
    candidates = [name]
    if prefix and not name.lower().startswith(prefix.lower()):
        candidates.append(prefix + name)
    if not name.upper().startswith("INBOX"):
        candidates.append(f"INBOX{delim}{name}")
    candidates = list(dict.fromkeys(candidates))
    for candidate in candidates:
        if candidate.lower() in existing:
            return existing[candidate.lower()]
    errors = []
    for candidate in candidates:
        typ, data = conn.create(_quote(candidate))
        if typ == "OK":
            conn.subscribe(_quote(candidate))  # sonst zeigen manche Webmailer den Ordner nicht an
            log.info("Ordner %s angelegt", candidate)
            return candidate
        errors.append(f"{candidate}: {(data or [b''])[0]!r}")
    raise RuntimeError(tr(
        f"Abruf abgebrochen, nichts verändert: Ordner {name} ließ sich nicht anlegen "
        f"({'; '.join(errors)}). Lege ihn im Webmail selbst an oder lass IMAP_MOVE_TO leer.",
        f"Fetching stopped, nothing changed: folder {name} could not be created "
        f"({'; '.join(errors)}). Create it yourself in webmail or leave IMAP_MOVE_TO empty.",
    ))


def _uidvalidity(conn: imaplib.IMAP4) -> str:
    _, data = conn.response("UIDVALIDITY")
    value = data[0] if data else None
    return value.decode() if isinstance(value, bytes) else str(value or "0")


def poll(handler: Callable[[bytes], object]) -> int:
    """Neue Mails an handler geben, danach als gelesen markieren bzw. verschieben."""
    conn = _connect()
    count = 0
    try:
        conn.login(settings.imap_user, settings.imap_password)
        typ, _ = conn.select(_quote(settings.imap_folder))
        if typ != "OK":
            raise RuntimeError(tr(f"Ordner {settings.imap_folder} nicht gefunden",
                                  f"Folder {settings.imap_folder} not found"))
        move_to = settings.imap_move_to
        can_move = can_uid_expunge = False
        if move_to:
            move_to = resolve_target_folder(conn, move_to)
            _, caps = conn.capability()
            caps_set = set((caps[0] or b"").upper().split())
            can_move, can_uid_expunge = b"MOVE" in caps_set, b"UIDPLUS" in caps_set

        state_key = None
        last_uid = 0
        if settings.imap_recipient:
            state_key = f"imap_last_uid:{settings.imap_folder}:{_uidvalidity(conn)}"
            last_uid = int(db.get_state(state_key, "0") or 0)
            if last_uid:
                criteria = f"UID {last_uid + 1}:* {recipient_criteria(settings.imap_recipient)}"
            else:
                since = _imap_date(date.today() - timedelta(days=FIRST_RUN_DAYS))
                criteria = f"SINCE {since} {recipient_criteria(settings.imap_recipient)}"
        else:
            # Mit Zielordner ist alles im Eingang neu, sonst nur Ungelesenes
            criteria = "ALL" if move_to else "UNSEEN"
        # "UID n:*" liefert immer auch die höchste UID – deshalb nachfiltern
        uids = [u for u in _search(conn, criteria) if u > last_uid]
        if not settings.imap_recipient and len(uids) > SAFETY_LIMIT:
            raise RuntimeError(tr(
                f"Abruf abgebrochen, nichts verändert: Im Ordner {settings.imap_folder} liegen {len(uids)} "
                "Mails. Das sieht nach deinem normalen Postfach aus. Bei einem Sammelpostfach IMAP_RECIPIENT "
                "setzen, sonst ein eigenes Postfach nur fürs CRM verwenden.",
                f"Fetching stopped, nothing changed: folder {settings.imap_folder} contains {len(uids)} "
                "emails. That looks like your regular mailbox. For a catch-all mailbox set IMAP_RECIPIENT, "
                "otherwise use a separate mailbox just for the CRM.",
            ))
        uids = uids[:MAX_PER_POLL]

        copied: list[bytes] = []
        for uid in uids:
            uid_b = str(uid).encode()
            typ, parts = conn.uid("FETCH", uid_b, "(BODY.PEEK[])")
            raw = next((p[1] for p in parts or [] if isinstance(p, tuple) and len(p) > 1), None)
            if typ == "OK" and raw is not None:
                try:
                    handler(raw)
                except Exception:  # noqa: BLE001 – eine kaputte Mail darf den Abruf nicht blockieren
                    log.exception("Fehler beim Verarbeiten von UID %s", uid)
                conn.uid("STORE", uid_b, "+FLAGS", "(\\Seen)")
                move_error = None
                if move_to:
                    if can_move:
                        typ, data = conn.uid("MOVE", uid_b, _quote(move_to))
                    else:
                        typ, data = conn.uid("COPY", uid_b, _quote(move_to))
                        if typ == "OK":
                            conn.uid("STORE", uid_b, "+FLAGS", "(\\Deleted)")
                            copied.append(uid_b)
                    if typ != "OK":
                        move_error = tr(f"Verschieben nach {move_to} fehlgeschlagen",
                                        f"Moving to {move_to} failed") + f": {(data or [b''])[0]!r}"
                count += 1
                if state_key:
                    db.set_state(state_key, str(uid))
                if move_error:
                    raise RuntimeError(move_error + tr(" – Abruf gestoppt, restliche Mails unverändert.",
                                                       " – fetching stopped, remaining emails unchanged."))
            elif state_key:
                db.set_state(state_key, str(uid))
        if copied:
            if can_uid_expunge:
                conn.uid("EXPUNGE", b",".join(copied))
            elif not settings.imap_recipient:
                conn.expunge()  # eigenes Postfach: löscht nur, was das CRM markiert hat
            # Sammelpostfach ohne UIDPLUS: nicht expungen, sonst wären auch deine eigenen
            # zum Löschen markierten Mails endgültig weg. Die Kopien bleiben als gelöscht markiert.
    finally:
        try:
            conn.logout()
        except Exception:  # noqa: BLE001
            pass
    return count
