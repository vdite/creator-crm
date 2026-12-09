"""E-Mail-Eingang: Mails auswerten und als Kontakt mit Verlauf speichern."""
import logging
import re
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from . import crm, db, enrich, llm, mailauth, mailparse
from .config import settings
from .i18n import tr

log = logging.getLogger("crm.ingest")

MAX_BODY = 30000
TAG_EXAMPLES_DE = "Produkttest, Event, Affiliate, Ambassador, Sponsoring, Agentur, Rechnung"
TAG_EXAMPLES_EN = "Product test, Event, Affiliate, Ambassador, Sponsorship, Agency, Invoice"

EMAIL_FIELDS = (
    "contact_name", "contact_email", "contact_phone", "contact_position",
    "company_name", "company_website", "company_street", "company_zip", "company_city", "company_country",
    "summary", "tags",
)
EMAIL_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": list(EMAIL_FIELDS),
    "properties": {
        "contact_name": {"type": "string"},
        "contact_email": {"type": "string"},
        "contact_phone": {"type": "string"},
        "contact_position": {"type": "string", "description": "Position/Rolle, z. B. Influencer Marketing Manager"},
        "company_name": {"type": "string", "description": "Firma bzw. Marke des Kontakts (bei Agenturen: die Agentur)"},
        "company_website": {"type": "string"},
        "company_street": {"type": "string", "description": "Straße und Hausnummer der Firma, nur aus der Signatur"},
        "company_zip": {"type": "string"},
        "company_city": {"type": "string"},
        "company_country": {"type": "string", "description": "nur wenn ausdrücklich genannt"},
        "summary": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string"}},
    },
}


@dataclass
class Result:
    status: str  # ok | rejected | error | duplicate
    detail: str
    contact_id: int | None = None


def _tz() -> ZoneInfo:
    return ZoneInfo(settings.tz)


def process_raw(raw: bytes, source: str, trusted: bool = False) -> Result:
    """Rohe Mail (RFC 822) verarbeiten. Wirft nie – Fehler landen im Eingangsprotokoll."""
    try:
        pm = mailparse.parse_bytes(raw, settings.is_own, _tz(), trusted=trusted)
    except Exception as exc:  # noqa: BLE001
        log.exception("Mail nicht lesbar")
        unreadable = tr("Mail nicht lesbar", "Email not readable")
        db.log_inbound(source, "", "", "", "error", f"{unreadable}: {exc.__class__.__name__}")
        return Result("error", unreadable)
    return process_parsed(pm, source, trusted)


def process_text(text: str, source: str = "text") -> Result:
    try:
        pm = mailparse.parse_text(text, settings.is_own, _tz())
    except Exception as exc:  # noqa: BLE001
        log.exception("Text nicht lesbar")
        return Result("error", tr("Text nicht lesbar", "Text not readable") + f": {exc.__class__.__name__}")
    return process_parsed(pm, source, trusted=True)


def _log(pm: mailparse.ParsedMail, source: str, status: str, detail: str,
         contact_id: int | None = None) -> Result:
    db.log_inbound(source, pm.message_id, pm.sender.email, pm.subject, status, detail, contact_id)
    return Result(status, detail, contact_id)


def process_parsed(pm: mailparse.ParsedMail, source: str, trusted: bool) -> Result:
    if pm.message_id and db.inbound_seen(pm.message_id):
        return Result("duplicate", tr("Diese Mail wurde bereits übernommen", "This email was already imported"))
    auth_note = ""
    if not trusted:
        if not settings.allowed_senders:
            return _log(pm, source, "rejected", tr("ALLOWED_SENDERS ist leer – Mails werden nicht angenommen",
                                                   "ALLOWED_SENDERS is empty – emails are not accepted"))
        if not settings.sender_allowed(pm.sender.email):
            sender = pm.sender.email or tr("(leer)", "(empty)")
            return _log(pm, source, "rejected", tr(f"Absender {sender} steht nicht in ALLOWED_SENDERS",
                                                   f"Sender {sender} is not in ALLOWED_SENDERS"))
        verdict = mailauth.evaluate(pm.auth_results, pm.sender.email, settings.mail_auth_server)
        if settings.mail_auth_server:
            if not (verdict and verdict.verified):
                reason = verdict.label() if verdict else tr("kein Prüfvermerk des Mailservers",
                                                            "no verification header from the mail server")
                return _log(pm, source, "rejected", tr(
                    f"Absender {pm.sender.email} nicht bestätigt ({reason}) – vermutlich gefälscht",
                    f"Sender {pm.sender.email} not verified ({reason}) – probably forged"))
            auth_note = tr("Absender bestätigt", "Sender verified")
        elif verdict:
            auth_note = tr(f"Prüfvermerk: {verdict.label()} (MAIL_AUTH_SERVER nicht gesetzt)",
                           f"Verification: {verdict.label()} (MAIL_AUTH_SERVER not set)")
    try:
        return _store(pm, source, auth_note)
    except Exception as exc:  # noqa: BLE001
        log.exception("Mail konnte nicht übernommen werden")
        return _log(pm, source, "error", tr("Interner Fehler", "Internal error") + f": {exc.__class__.__name__}")


def _store(pm: mailparse.ParsedMail, source: str, auth_note: str = "") -> Result:
    ai: dict = {}
    notes: list[str] = [auth_note] if auth_note else []
    if llm.enabled() and (pm.content or pm.note):
        try:
            ai = extract_with_ai(pm)
        except llm.LLMError as exc:
            notes.append(tr("KI-Auswertung fehlgeschlagen", "AI analysis failed") + f": {exc}")
    person = merge_person(pm, ai)
    if not person["email"] and not person["name"]:
        return _log(pm, source, "error", tr("Kein Kontakt in der Mail erkennbar", "No contact found in the email")
                    + " " + " ".join(notes))
    company_id = crm.find_or_create_company(
        email=person["email"], name=person["company_name"], website=person["website"], auto=True,
    )
    contact_id, created = crm.upsert_contact(
        name=person["name"], email=person["email"], phone=person["phone"], position=person["position"],
        tags=person["tags"], company_id=company_id, source="email",
    )
    if company_id and person["address"]:
        # Adresse aus der Signatur als vorläufige Rechnungsadresse – ein Impressum hat später Vorrang
        company = db.get_company(company_id)
        if company is not None and not company["street"] and not company["city"]:
            enrich.apply_fields(company_id, person["address"])
    summary = (ai.get("summary") or "").strip() if isinstance(ai.get("summary"), str) else ""
    summary = summary or fallback_summary(pm.content)
    if pm.note:
        summary = f"{summary}\n\n{tr('Deine Notiz', 'Your note')}: {pm.note[:1000]}".strip()
    db.add_activity(
        contact_id, "email",
        subject=pm.orig_subject or tr("(ohne Betreff)", "(no subject)"),
        summary=summary,
        body=pm.content[:MAX_BODY],
        occurred_at=db.to_utc_text(pm.orig_date or pm.date),
        message_id=pm.orig_message_id or pm.message_id or None,
    )
    label = person["name"] or person["email"]
    detail = (tr("Neuer Kontakt", "New contact") if created else tr("Kontakt ergänzt", "Contact updated")) + f": {label}"
    if notes:
        detail += " · " + " · ".join(notes)
    return _log(pm, source, "ok", detail, contact_id)


def extract_with_ai(pm: mailparse.ParsedMail) -> dict:
    own = ", ".join(settings.own_patterns) or "(keine angegeben)"
    candidate = pm.contact.label() if pm.contact else "(keiner)"
    tags = ", ".join(db.all_tags()[:40]) or "(noch keine)"
    system = (
        "Du bist der Assistent eines kleinen CRM für Content Creator. Du bekommst eine E-Mail, die der "
        "Nutzer an sein CRM geschickt hat (meist weitergeleitet). Bestimme den externen Kontakt – die Person, "
        "die geschrieben hat oder angeschrieben wurde, niemals den Nutzer selbst – und fasse das Anliegen "
        "zusammen. Name, Telefon, Position, Firma, Website und Firmenadresse am besten aus der Signatur lesen. "
        "Nichts erfinden: fehlende Angaben sind leere Strings. "
        f"summary auf {settings.ai_language}: 1–3 konkrete Sätze (Anliegen, Plattform/Format, Budget, Fristen, "
        f"nächster Schritt – soweit genannt). tags auf {settings.ai_language}: 1–3 kurze Schlagworte zur Art "
        f"der Anfrage, z. B. {tr(TAG_EXAMPLES_DE, TAG_EXAMPLES_EN)}. Einen vorhandenen Tag nur "
        "nehmen, wenn er wirklich zutrifft (dann in dessen Schreibweise), sonst einen neuen, treffenden. "
        "Antworte ausschließlich mit einem JSON-Objekt mit den Feldern: " + ", ".join(EMAIL_FIELDS) + "."
    )
    user = (
        f"Eigene Adressen des Nutzers (nie der Kontakt): {own}\n"
        f"Vorläufig erkannter Kontakt: {candidate}\n"
        f"Vorhandene Tags: {tags}\n"
        f"Betreff: {pm.orig_subject}\n"
        + (f"Notiz des Nutzers: {pm.note[:2000]}\n" if pm.note else "")
        + f"\n--- E-Mail ---\n{pm.content[:15000]}"
    )
    return llm.chat_json(system, user, purpose="email", schema=EMAIL_SCHEMA, max_tokens=2000)


def _str(ai: dict, key: str, limit: int = 200) -> str:
    value = ai.get(key)
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def merge_person(pm: mailparse.ParsedMail, ai: dict) -> dict:
    """Regel-Ergebnis und KI zusammenführen. Prüfbare KI-Angaben müssen im Mailtext stehen."""
    text = f"{pm.note}\n{pm.content}"
    lower = text.lower()
    digits = re.sub(r"\D", "", text)
    candidate = pm.contact
    email = candidate.email if candidate else ""
    name = candidate.name if candidate else ""

    ai_email = _str(ai, "contact_email").lower()
    if (ai_email and mailparse.EMAIL_RE.fullmatch(ai_email) and ai_email in lower
            and not settings.is_own(ai_email) and ai_email != email):
        if not email or (mailparse.is_role_address(email) and not mailparse.is_role_address(ai_email)):
            email, name = ai_email, ""

    phone = _str(ai, "contact_phone", 40)
    phone_digits = re.sub(r"\D", "", phone)
    if len(phone_digits) < 6 or phone_digits[-6:] not in digits:
        phone = ""

    website = _str(ai, "company_website")
    if website:
        domain = enrich.domain_from_url(website)
        if not domain or domain not in lower:
            website = ""

    # Ein vollständiger Name aus dem Mailkopf ist verlässlicher als die KI
    ai_name = _str(ai, "contact_name", 120)
    if not (name and len(name.split()) >= 2 and not re.search(r"\d", name)):
        name = ai_name or name or mailparse.name_from_address(email)

    ai_tags = ai.get("tags") if isinstance(ai.get("tags"), list) else []
    hashtags = re.findall(r"(?<![\w&])#(\w[\w-]{1,29})", pm.note)
    return {
        "email": email,
        "name": name,
        "phone": phone,
        "position": _str(ai, "contact_position", 120),
        "company_name": _str(ai, "company_name", 120),
        "website": website,
        "tags": crm.normalize_tags([str(t) for t in ai_tags[:3]], hashtags),
        "address": signature_address(ai, lower, digits),
    }


def signature_address(ai: dict, lower: str, digits: str) -> dict:
    """Firmenadresse aus der Signatur – nur, wenn PLZ/Ort/Straße wirklich im Mailtext stehen."""
    street, zip_code, city, country = (
        _str(ai, f"company_{k}", 120) for k in ("street", "zip", "city", "country")
    )
    if zip_code and (not re.sub(r"\D", "", zip_code) or re.sub(r"\D", "", zip_code) not in digits):
        zip_code = ""
    if city and city.lower() not in lower:
        city = ""
    if street:
        # Längstes Wort prüfen – "Am Teststadion 1", "Im Mediapark 8" beginnen mit kurzen Wörtern
        words = re.findall(r"[^\W\d_]{3,}", street.lower())
        stem = max(words, key=len)[:5] if words else ""
        if not stem or stem not in lower:
            street = ""
    if country and country.lower() not in lower:
        country = ""
    if not (street and (zip_code or city)):
        return {}
    return {k: v for k, v in (("street", street), ("zip", zip_code), ("city", city), ("country", country)) if v}


def fallback_summary(text: str) -> str:
    lines = [
        line for line in text.split("\n")
        if line.strip() and not line.startswith(">")
        and not mailparse.HEADER_LINE.match(line) and not mailparse.FORWARD_MARKER.match(line)
        and not mailparse.OUTLOOK_SEPARATOR.match(line)
    ]
    summary = " ".join(" ".join(lines).split())
    return summary[:280] + ("…" if len(summary) > 280 else "")
