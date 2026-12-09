"""E-Mails zerlegen: Weiterleitungen erkennen, eigentlichen Kontakt und Text herausziehen."""
import email
import re
from dataclasses import dataclass, field
from datetime import datetime, tzinfo
from email import policy
from email.message import EmailMessage
from email.utils import getaddresses, parsedate_to_datetime
from typing import Callable

from bs4 import BeautifulSoup

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")

BLOCK_TAGS = [
    "p", "div", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "table", "section",
    "article", "header", "footer", "ul", "ol", "hr", "address", "dt", "dd", "pre", "main", "nav",
]

# Kopfzeilen weitergeleiteter Nachrichten in den gängigen Sprachen der Mailprogramme
_HEADER_KEYS = {
    "from": "from", "von": "from", "absender": "from", "de": "from", "da": "from", "van": "from",
    "date": "date", "datum": "date", "gesendet": "date", "sent": "date", "envoyé": "date",
    "fecha": "date", "verzonden": "date",
    "subject": "subject", "betreff": "subject", "objet": "subject", "oggetto": "subject",
    "asunto": "subject", "onderwerp": "subject",
    "to": "to", "an": "to", "à": "to", "para": "to", "aan": "to",
    "cc": "cc", "kopie": "cc",
    "reply-to": "reply_to", "antwort an": "reply_to",
}
HEADER_LINE = re.compile(
    r"^[\s>]*[*_]*\s*(" + "|".join(sorted(map(re.escape, _HEADER_KEYS), key=len, reverse=True))
    + r")\s*[*_]*\s*:\s*[*_]*\s*(.*)$",
    re.IGNORECASE,
)
FORWARD_MARKER = re.compile(
    r"^[\s>]*[-_=*]*\s*(forwarded message|original message|weitergeleitete nachricht|"
    r"ursprüngliche nachricht|originalnachricht|begin forwarded message|"
    r"anfang der weitergeleiteten (?:nachricht|e-mail)|message transféré|mensaje reenviado|"
    r"messaggio inoltrato|doorgestuurd bericht)\s*:?\s*[-_=*]*\s*$",
    re.IGNORECASE,
)
OUTLOOK_SEPARATOR = re.compile(r"^\s*_{10,}\s*$")
WROTE_START = re.compile(r"^[\s>]*(?:am|on|le|el|il|op)\b", re.IGNORECASE)
WROTE_RE = re.compile(r"\b(?:schrieb|wrote|a écrit|escribió|ha scritto|schreef)\b", re.IGNORECASE)
FWD_SUBJECT = re.compile(r"^\s*(?:(?:fwd?|wg|tr|rv|enc|weitergeleitet)\s*:\s*)+", re.IGNORECASE)
RE_SUBJECT = re.compile(r"^\s*(?:(?:re|aw|antw|sv)\s*:\s*)+", re.IGNORECASE)
ROLE_LOCALPARTS = {
    "info", "kontakt", "contact", "hello", "hallo", "hi", "office", "mail", "post", "team", "service",
    "support", "noreply", "no-reply", "donotreply", "newsletter", "marketing", "presse", "press",
    "pr", "sales", "vertrieb", "buchhaltung", "rechnung", "invoice", "billing", "partner",
    "partnerships", "kooperation", "cooperation", "collab", "influencer", "social", "events",
}

MONTHS = {
    "jan": 1, "januar": 1, "january": 1, "jän": 1, "jänner": 1,
    "feb": 2, "februar": 2, "february": 2,
    "mär": 3, "mrz": 3, "märz": 3, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "mai": 5, "may": 5,
    "jun": 6, "juni": 6, "june": 6, "jul": 7, "juli": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "okt": 10, "oktober": 10, "oct": 10, "october": 10,
    "nov": 11, "november": 11, "dez": 12, "dezember": 12, "dec": 12, "december": 12,
}


@dataclass
class Person:
    name: str = ""
    email: str = ""

    def label(self) -> str:
        if self.name and self.email:
            return f"{self.name} <{self.email}>"
        return self.name or self.email


@dataclass
class ParsedMail:
    message_id: str = ""
    sender: Person = field(default_factory=Person)
    recipients: list[Person] = field(default_factory=list)
    subject: str = ""
    date: datetime | None = None
    # attached | direct | forward | bcc | quoted | text
    mode: str = "text"
    note: str = ""            # Text, den du beim Weiterleiten dazugeschrieben hast
    content: str = ""         # relevanter Mailtext (weitergeleitete Nachricht bzw. ganze Mail)
    orig_subject: str = ""
    orig_date: datetime | None = None
    orig_message_id: str = ""
    candidates: list[Person] = field(default_factory=list)
    auth_results: list[str] = field(default_factory=list)  # Prüfvermerke des Mailservers, oberster zuerst

    @property
    def contact(self) -> Person | None:
        return self.candidates[0] if self.candidates else None


# --- Text ----------------------------------------------------------------------

def normalize_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ").replace("​", "")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def html_to_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "head", "noscript", "svg", "template", "iframe", "object"]):
        tag.decompose()
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for tag in soup.find_all(BLOCK_TAGS):
        tag.insert_before("\n")
        tag.insert_after("\n")
    for tag in soup.find_all(["td", "th"]):
        tag.insert_after(" ")
    return normalize_text(soup.get_text())


def _part_text(part) -> str:
    try:
        content = part.get_content()
    except Exception:  # noqa: BLE001 – kaputte Kodierungen tolerieren
        payload = part.get_payload(decode=True) or b""
        content = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
    if isinstance(content, bytes):
        content = content.decode("utf-8", errors="replace")
    if part.get_content_type() == "text/html":
        return html_to_text(content)
    return normalize_text(content)


def body_text(msg: EmailMessage) -> str:
    def body(kind: str):
        try:
            return msg.get_body(preferencelist=(kind,))
        except Exception:  # noqa: BLE001
            return None

    plain, html = body("plain"), body("html")
    plain_text = _part_text(plain) if plain is not None else ""
    if html is not None and len(plain_text) < 200:
        html_text = _part_text(html)
        if len(html_text) > len(plain_text):
            return html_text
    if plain_text:
        return plain_text
    for part in msg.walk():
        if part.get_content_maintype() == "text" and not part.is_attachment():
            return _part_text(part)
    return ""


# --- Personen & Datum ----------------------------------------------------------

def _clean_name(name: str) -> str:
    # "Mia Mustermann | Marke", "Max – Marke XY", "Erika (Agentur)" -> nur die Person
    name = re.split(r"\s*\|\s*|\s+[–—-]\s+|\s+/\s+", name.strip(" \"'"))[0]
    name = re.sub(r"\([^)]*\)", " ", name)
    name = re.sub(r"[\"'<>\[\]()*]", " ", name)
    name = re.sub(r"\s+", " ", name).strip(" ,;:-")
    if EMAIL_RE.search(name):
        return ""
    # Outlook-Schreibweise "Mustermann, Max" -> "Max Mustermann"
    if name.count(",") == 1:
        last, first = (p.strip() for p in name.split(","))
        if last and first and len(last.split()) <= 2 and len(first.split()) <= 2:
            name = f"{first} {last}"
    return name[:120]


def name_from_address(address: str) -> str:
    local = address.split("@", 1)[0].lower()
    if local in ROLE_LOCALPARTS:
        return ""
    parts = re.split(r"[._-]", local)
    if len(parts) == 2 and all(len(p) >= 2 and p.isalpha() for p in parts):
        return " ".join(p.capitalize() for p in parts)
    return ""


def is_role_address(address: str) -> bool:
    local = address.split("@", 1)[0].lower()
    return local in ROLE_LOCALPARTS or local.startswith(("noreply", "no-reply", "donotreply", "mailer-daemon"))


def parse_people(value: str) -> list[Person]:
    """Personen aus einer Kopfzeile wie "Max <max@x.de>; Erika [mailto:erika@y.de]" lesen."""
    value = (value or "").replace("mailto:", " ")
    people: list[Person] = []
    prev_end = 0
    for m in EMAIL_RE.finditer(value):
        before = value[prev_end:m.start()]
        before = re.split(r"[;]|>\s*,", before)[-1]
        people.append(Person(_clean_name(before), m.group(0).lower().strip(".")))
        prev_end = m.end()
    if not people and value.strip():
        name = _clean_name(value)
        if name:
            people.append(Person(name, ""))
    return people


def _person_from_header(msg: EmailMessage, header: str) -> list[Person]:
    values = msg.get_all(header, [])
    people = []
    for name, addr in getaddresses([str(v) for v in values]):
        if addr and "@" in addr:
            people.append(Person(_clean_name(name), addr.strip().lower()))
    return people


def parse_loose_date(value: str, tz: tzinfo) -> datetime | None:
    value = (value or "").strip()
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value)
        if dt is not None:
            return dt if dt.tzinfo else dt.replace(tzinfo=tz)
    except (TypeError, ValueError, IndexError):
        pass
    y = mo = d = None
    if m := re.search(r"(\d{4})-(\d{2})-(\d{2})", value):
        y, mo, d = int(m[1]), int(m[2]), int(m[3])
    elif m := re.search(r"(\d{1,2})\.(\d{1,2})\.(\d{2,4})", value):
        d, mo, y = int(m[1]), int(m[2]), int(m[3])
    else:
        for m in re.finditer(r"(\d{1,2})\.?\s+([A-Za-zÄÖÜäöü]+)\.?,?\s+(\d{4})", value):
            if m[2].lower() in MONTHS:
                d, mo, y = int(m[1]), MONTHS[m[2].lower()], int(m[3])
                break
        else:
            for m in re.finditer(r"([A-Za-zÄÖÜäöü]+)\.?\s+(\d{1,2}),?\s+(\d{4})", value):
                if m[1].lower() in MONTHS:
                    mo, d, y = MONTHS[m[1].lower()], int(m[2]), int(m[3])
                    break
    if y is None:
        return None
    if y < 100:
        y += 2000
    hour = minute = 0
    if t := re.search(r"(\d{1,2}):(\d{2})(?::\d{2})?\s*(am|pm|a\.m\.|p\.m\.)?", value, re.IGNORECASE):
        hour, minute = int(t[1]), int(t[2])
        suffix = (t[3] or "").lower().replace(".", "")
        if suffix == "pm" and hour < 12:
            hour += 12
        elif suffix == "am" and hour == 12:
            hour = 0
    try:
        return datetime(y, mo, d, hour, minute, tzinfo=tz)
    except ValueError:
        return None


def _header_date(msg: EmailMessage) -> datetime | None:
    try:
        header = msg["date"]
        return header.datetime if header is not None else None
    except Exception:  # noqa: BLE001
        return None


def clean_subject(subject: str) -> str:
    subject = re.sub(r"\s+", " ", subject or "").strip()
    while True:
        new = RE_SUBJECT.sub("", FWD_SUBJECT.sub("", subject)).strip()
        if new == subject:
            return subject
        subject = new


# --- Weiterleitungen -------------------------------------------------------------

@dataclass
class HeaderBlock:
    start: int
    end: int
    fields: dict[str, str]


def find_header_blocks(lines: list[str]) -> list[HeaderBlock]:
    """Zusammenhängende Kopfzeilen-Blöcke (Von/Datum/Betreff/An …) im Mailtext finden."""
    blocks: list[HeaderBlock] = []
    n = len(lines)
    i = 0
    while i < n:
        if not HEADER_LINE.match(lines[i]):
            i += 1
            continue
        fields: dict[str, str] = {}
        last = None
        end = i
        j = i
        while j < n:
            line = lines[j]
            if not line.strip(" >"):
                k = j + 1
                while k < n and not lines[k].strip(" >") and k - j <= 2:
                    k += 1
                if k < n and k - j <= 2 and HEADER_LINE.match(lines[k]):
                    j = k
                    continue
                break
            m = HEADER_LINE.match(line)
            if m:
                key = _HEADER_KEYS[m.group(1).lower()]
                if key in fields:
                    break  # nächster Block beginnt
                fields[key] = m.group(2).strip()
                last = key
                end = j
            elif last and not fields[last]:
                fields[last] = line.strip(" >")
                end = j
            elif last in ("to", "cc") and EMAIL_RE.search(line) and ":" not in line[:15]:
                fields[last] += " " + line.strip(" >")
                end = j
            else:
                break
            j += 1
        if "from" in fields and len(fields) >= 2:
            blocks.append(HeaderBlock(i, end, fields))
            i = end + 1
        else:
            i += 1
    return blocks


def _wrote_people(lines: list[str]) -> list[Person]:
    """Absender aus Zitatköpfen wie "Am 3. Nov. 2025 schrieb Max <max@x.de>:" lesen."""
    people = []
    for idx, line in enumerate(lines):
        if not WROTE_START.match(line):
            continue
        joined = line if EMAIL_RE.search(line) else f"{line} {lines[idx + 1] if idx + 1 < len(lines) else ''}"
        if not WROTE_RE.search(joined):
            continue
        m = EMAIL_RE.search(joined)
        if not m:
            continue
        before = joined[:m.start()]
        name = re.split(r"\b(?:schrieb|wrote|uhr|am|pm|um|at)\b|\d", before, flags=re.IGNORECASE)[-1]
        people.append(Person(_clean_name(name), m.group(0).lower()))
    return people


def _external(people: list[Person], is_own: Callable[[str], bool]) -> list[Person]:
    result, seen = [], set()
    for p in people:
        key = p.email or p.name.lower()
        if not key or key in seen or (p.email and is_own(p.email)):
            continue
        seen.add(key)
        result.append(p)
    # Echte Personen vor info@/noreply@-Adressen
    return sorted(result, key=lambda p: bool(p.email) and is_role_address(p.email))


def _from_blocks(lines: list[str], blocks: list[HeaderBlock], is_own) -> list[Person]:
    froms = [p for b in blocks for p in parse_people(b.fields.get("from", ""))]
    wrote = _wrote_people(lines[blocks[0].start:] if blocks else lines)
    reply_to = [p for b in blocks[:1] for p in parse_people(b.fields.get("reply_to", ""))]
    tos = [p for b in blocks[:1] for p in parse_people(b.fields.get("to", "") + " ; " + b.fields.get("cc", ""))]
    primary = _external(froms[:1] + reply_to, is_own)
    if primary:
        return primary + _external(froms[1:] + wrote, is_own)
    return _external(froms + wrote + tos, is_own)


def _marker_before(lines: list[str], start: int) -> int:
    for k in range(start - 1, max(-1, start - 4), -1):
        if FORWARD_MARKER.match(lines[k]) or OUTLOOK_SEPARATOR.match(lines[k]):
            return k
    return start


def _find_attached(msg: EmailMessage) -> EmailMessage | None:
    for part in msg.walk():
        if part is msg:
            continue
        ctype = part.get_content_type()
        if ctype == "message/rfc822":
            inner = part.get_content()
            if isinstance(inner, EmailMessage):
                return inner
        filename = (part.get_filename() or "").lower()
        if filename.endswith(".eml") and ctype in ("application/octet-stream", "message/rfc822", "text/plain"):
            payload = part.get_payload(decode=True)
            if payload:
                return email.message_from_bytes(payload, policy=policy.default)
    return None


def analyze(msg: EmailMessage, is_own: Callable[[str], bool], tz: tzinfo, trusted: bool = False) -> ParsedMail:
    senders = _person_from_header(msg, "from")
    pm = ParsedMail(
        message_id=str(msg.get("message-id", "") or "").strip(),
        sender=senders[0] if senders else Person(),
        recipients=_person_from_header(msg, "to") + _person_from_header(msg, "cc"),
        subject=re.sub(r"\s+", " ", str(msg.get("subject", "") or "")).strip(),
        date=_header_date(msg),
        auth_results=[str(v) for v in msg.get_all("authentication-results", [])],
    )
    pm.orig_subject = clean_subject(pm.subject)
    pm.orig_date = pm.date
    text = body_text(msg)

    # 1) Als Anhang weitergeleitet – die zuverlässigste Variante
    inner = _find_attached(msg)
    if inner is not None:
        inner_pm = analyze(inner, is_own, tz, trusted=True)
        pm.mode = "attached"
        pm.note = text
        pm.content = inner_pm.content
        pm.orig_subject = inner_pm.orig_subject or pm.orig_subject
        pm.orig_date = inner_pm.date or pm.date
        pm.orig_message_id = inner_pm.message_id
        pm.candidates = inner_pm.candidates
        return pm

    lines = text.split("\n")
    blocks = find_header_blocks(lines)
    external_sender = pm.sender.email and not is_own(pm.sender.email)
    marker = any(FORWARD_MARKER.match(line) for line in lines)
    forward_signal = bool(FWD_SUBJECT.match(pm.subject)) or marker

    # 2) Direkt hochgeladene Original-Mail eines Kontakts
    if trusted and external_sender:
        pm.mode = "direct"
        pm.content = text
        pm.candidates = _external([pm.sender] + _person_from_header(msg, "reply-to"), is_own)
        return pm

    external_recipients = _external(pm.recipients, is_own)
    # 3) Weitergeleitet (inline) – oder 5) Zitatverlauf ohne eindeutiges Signal
    if blocks and (forward_signal or not external_recipients):
        first = blocks[0]
        cut = _marker_before(lines, first.start)
        pm.mode = "forward" if forward_signal else "quoted"
        pm.note = "\n".join(lines[:cut]).strip()
        pm.content = "\n".join(lines[cut:]).strip()
        if first.fields.get("subject"):
            pm.orig_subject = clean_subject(first.fields["subject"])
        pm.orig_date = parse_loose_date(first.fields.get("date", ""), tz) or pm.date
        pm.candidates = _from_blocks(lines, blocks, is_own)
        if pm.candidates:
            return pm

    # 4) Du hast die CRM-Adresse in BCC gesetzt: Kontakt ist der Empfänger
    if external_recipients:
        pm.mode = "bcc"
        pm.note = ""
        pm.content = text
        pm.candidates = external_recipients
        return pm

    # 6) Nichts Eindeutiges – evtl. findet die KI den Kontakt im Text (z. B. Signatur)
    if not pm.content:
        pm.content = text
        pm.mode = "forward" if forward_signal else "text"
    pm.candidates = pm.candidates or _external(_wrote_people(lines), is_own)
    if not pm.candidates and external_sender:
        pm.candidates = [pm.sender]
    return pm


def parse_bytes(raw: bytes, is_own: Callable[[str], bool], tz: tzinfo, trusted: bool = False) -> ParsedMail:
    msg = email.message_from_bytes(raw, policy=policy.default)
    return analyze(msg, is_own, tz, trusted=trusted)


def parse_text(text: str, is_own: Callable[[str], bool], tz: tzinfo) -> ParsedMail:
    """Eingefügten Text (z. B. aus dem Mailprogramm oder einer DM kopiert) wie eine Mail behandeln."""
    msg = EmailMessage()
    msg.set_content(text)
    return analyze(msg, is_own, tz, trusted=True)
