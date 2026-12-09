"""Hintergrund-Recherche: Website, Impressum, Rechnungsadresse."""
import ipaddress
import logging
import re
import socket
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from . import db, llm
from .config import settings
from .i18n import tr
from .mailparse import html_to_text

log = logging.getLogger("crm.enrich")

FREEMAIL = {
    "gmail.com", "googlemail.com", "gmx.de", "gmx.net", "gmx.at", "gmx.ch", "gmx.com", "web.de",
    "t-online.de", "outlook.com", "outlook.de", "hotmail.com", "hotmail.de", "live.com", "live.de",
    "msn.com", "yahoo.com", "yahoo.de", "ymail.com", "icloud.com", "me.com", "mac.com", "aol.com",
    "aol.de", "freenet.de", "posteo.de", "posteo.net", "mailbox.org", "proton.me", "protonmail.com",
    "pm.me", "arcor.de", "online.de", "mail.de", "email.de", "vodafone.de", "kabelmail.de", "mail.com",
    "yandex.com", "zoho.com", "tutanota.com", "tutanota.de", "tuta.io", "hey.com", "fastmail.com",
    "bluewin.ch", "a1.net", "chello.at", "aon.at",
}
# Domains, die nie "die Firma" sind (Social Media, Linkdienste, Plattformen)
NOT_COMPANY = {
    "instagram.com", "facebook.com", "linkedin.com", "tiktok.com", "youtube.com", "x.com", "twitter.com",
    "linktr.ee", "xing.com", "google.com", "bit.ly", "wa.me", "t.me", "pinterest.com", "threads.net",
    "calendly.com", "gstatic.com", "googleusercontent.com", "wikipedia.org", "northdata.de", "northdata.com",
    "handelsregister.de", "unternehmensregister.de", "firmenwissen.de", "dastelefonbuch.de", "gelbeseiten.de",
}
SECOND_LEVEL = {
    "co.uk", "org.uk", "ac.uk", "gov.uk", "me.uk", "com.au", "net.au", "org.au", "co.at", "or.at",
    "gv.at", "ac.at", "co.nz", "co.jp", "com.br", "com.tr", "co.za", "com.cn", "com.mx", "co.in",
    "com.pl", "com.es", "co.il", "com.sg", "com.hk",
}
COMPANY_TEXT_FIELDS = (
    "name", "legal_name", "website", "description", "street", "zip", "city", "country", "vat_id",
    "register", "managing_directors", "phone", "email", "impressum_url",
)
IMPRESSUM_WORDS = (
    ("impressum", 10), ("imprint", 9), ("legal notice", 8), ("legal-notice", 8),
    ("anbieterkennzeichnung", 8), ("mentions légales", 7), ("mentions-legales", 7),
    ("site notice", 7), ("legal", 3), ("kontakt", 1), ("contact", 1),
)
FALLBACK_PATHS = ("/impressum", "/impressum/", "/de/impressum", "/impressum.html", "/imprint", "/legal-notice")
IMPRESSUM_HINTS = re.compile(
    r"impressum|imprint|angaben gem|§\s*5|\bddg\b|\btmg\b|handelsregister|registergericht|"
    r"ust[.-]?\s*id|umsatzsteuer|geschäftsführ|vertretungsberechtigt|legal notice|managing director",
    re.IGNORECASE,
)


class FetchError(Exception):
    pass


# --- Domains ------------------------------------------------------------------

def registered_domain(host: str) -> str:
    host = (host or "").strip().lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    parts = host.split(".")
    if len(parts) <= 2:
        return host
    if ".".join(parts[-2:]) in SECOND_LEVEL:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def email_domain(address: str) -> str:
    if not address or "@" not in address:
        return ""
    return registered_domain(address.rsplit("@", 1)[1])


def company_domain_for_email(address: str) -> str:
    domain = email_domain(address)
    return "" if not domain or domain in FREEMAIL else domain


def normalize_website(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    if not re.match(r"^https?://", value, re.IGNORECASE):
        value = "https://" + value.lstrip("/")
    parsed = urlparse(value)
    if not parsed.hostname or "." not in parsed.hostname:
        return ""
    return f"{parsed.scheme.lower()}://{parsed.hostname.lower()}"


def domain_from_url(url: str) -> str:
    try:
        return registered_domain(urlparse(normalize_website(url)).hostname or "")
    except ValueError:
        return ""


def usable_company_site(url: str) -> bool:
    domain = domain_from_url(url)
    return bool(domain) and domain not in NOT_COMPANY and domain not in FREEMAIL


# --- Abruf (mit Schutz vor Zugriffen ins interne Netz) -------------------------

def _check_host(host: str, port: int) -> None:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise FetchError(tr(f"{host} ist nicht auflösbar", f"{host} cannot be resolved")) from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%", 1)[0])
        if not ip.is_global:
            raise FetchError(tr(f"{host} zeigt auf keine öffentliche Adresse", f"{host} does not point to a public address"))


def _decode(body: bytes, header_charset: str | None) -> str:
    charset = header_charset
    if not charset:
        m = re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", body[:4096], re.IGNORECASE)
        charset = m.group(1).decode() if m else "utf-8"
    try:
        return body.decode(charset, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


def fetch(url: str, max_bytes: int = 2_000_000) -> tuple[str, str]:
    """HTML-Seite laden. Jede Weiterleitung wird erneut gegen interne Adressen geprüft."""
    headers = {
        "User-Agent": settings.fetch_user_agent,
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
        "Accept-Language": "de-DE,de;q=0.9,en;q=0.7",
    }
    with httpx.Client(timeout=settings.fetch_timeout, follow_redirects=False, headers=headers) as client:
        for _ in range(6):
            parsed = urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise FetchError(tr("Nur http(s)-Adressen erlaubt", "Only http(s) addresses allowed"))
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            if port not in (80, 443):
                raise FetchError(tr("Nur Standard-Ports erlaubt", "Only standard ports allowed"))
            _check_host(parsed.hostname, port)
            try:
                with client.stream("GET", url) as resp:
                    if resp.is_redirect and resp.headers.get("location"):
                        url = urljoin(url, resp.headers["location"])
                        continue
                    if resp.status_code >= 400:
                        raise FetchError(f"HTTP {resp.status_code}")
                    ctype = resp.headers.get("content-type", "").lower()
                    if ctype and "html" not in ctype and "text/plain" not in ctype:
                        raise FetchError(tr("Keine HTML-Seite", "Not an HTML page"))
                    body = b""
                    for chunk in resp.iter_bytes():
                        body += chunk
                        if len(body) > max_bytes:
                            break
                    return str(resp.url), _decode(body, resp.charset_encoding)
            except httpx.HTTPError as exc:
                raise FetchError(tr("Abruf fehlgeschlagen", "Request failed") + f": {exc.__class__.__name__}") from exc
    raise FetchError(tr("Zu viele Weiterleitungen", "Too many redirects"))


def fetch_homepage(website: str) -> tuple[str, str]:
    """Startseite laden, bei Bedarf mit www.-Variante oder http."""
    base = normalize_website(website)
    host = urlparse(base).hostname or ""
    variants = [base]
    if not host.startswith("www."):
        variants.append(base.replace("://", "://www.", 1))
    variants.append(variants[-1].replace("https://", "http://", 1))
    error: FetchError | None = None
    for url in dict.fromkeys(variants):
        try:
            return fetch(url)
        except FetchError as exc:
            error = exc
    raise error or FetchError(tr("Website nicht erreichbar", "Website unreachable"))


# --- Seiten auswerten -----------------------------------------------------------

def link_candidates(base_url: str, html: str) -> list[tuple[int, str]]:
    """Links bewerten: Impressum > Imprint > Legal Notice > … > Kontakt."""
    soup = BeautifulSoup(html, "html.parser")
    scored: dict[str, int] = {}
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        label = " ".join([a.get_text(" "), a.get("title", ""), a.get("aria-label", "")]).lower()
        target = href.lower()
        score = 0
        for word, points in IMPRESSUM_WORDS:
            if word in label:
                score = max(score, points + 1)
            elif word in target:
                score = max(score, points)
        if not score:
            continue
        url = urljoin(base_url, href).split("#", 1)[0]
        if urlparse(url).scheme not in ("http", "https"):
            continue
        scored[url] = max(score, scored.get(url, 0))
    return sorted(((s, u) for u, s in scored.items()), key=lambda x: -x[0])


def page_text(html: str, limit: int = 12000) -> str:
    return html_to_text(html)[:limit]


def page_meta(html: str) -> tuple[str, str]:
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(" ").strip() if soup.title else ""
    desc = ""
    for attrs in ({"name": "description"}, {"property": "og:description"}):
        tag = soup.find("meta", attrs=attrs)
        if tag and tag.get("content"):
            desc = tag["content"].strip()
            break
    return title[:200], desc[:500]


def looks_like_impressum(text: str) -> bool:
    return len(IMPRESSUM_HINTS.findall(text)) >= 2 or bool(re.search(r"\bimpressum\b", text[:3000], re.I))


def find_impressum(website: str) -> dict:
    """Startseite und Impressum laden. Liefert Texte und Fundstellen, wirft FetchError."""
    home_url, home_html = fetch_homepage(website)
    title, desc = page_meta(home_html)
    result = {
        "website": normalize_website(home_url),
        "home_text": page_text(home_html, 3000),
        "home_title": title,
        "home_description": desc,
        "impressum_url": "",
        "impressum_text": "",
    }
    candidates = link_candidates(home_url, home_html)
    strong = [u for s, u in candidates if s >= 3]
    weak = [u for s, u in candidates if s < 3]
    fallbacks = [urljoin(result["website"] + "/", p.lstrip("/")) for p in FALLBACK_PATHS]
    tried = 0
    for url in list(dict.fromkeys(strong[:3] + fallbacks + weak[:1])):
        if tried >= 6:
            break
        tried += 1
        try:
            final, html = fetch(url)
        except FetchError:
            continue
        text = page_text(html)
        if looks_like_impressum(text):
            result["impressum_url"] = final
            result["impressum_text"] = text
            break
    if not result["impressum_text"] and looks_like_impressum(page_text(home_html, 20000)):
        # Manche Onepager haben das Impressum direkt auf der Startseite
        result["impressum_url"] = home_url
        result["impressum_text"] = page_text(home_html, 20000)[-12000:]
    return result


# --- KI-Auswertung ---------------------------------------------------------------

IMPRESSUM_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "name", "legal_name", "street", "zip", "city", "country", "vat_id", "register",
        "managing_directors", "phone", "email", "description",
    ],
    "properties": {
        "name": {"type": "string", "description": "Marken- bzw. Kurzname"},
        "legal_name": {"type": "string", "description": "Vollständige Firmierung inkl. Rechtsform"},
        "street": {"type": "string", "description": "Straße und Hausnummer"},
        "zip": {"type": "string"},
        "city": {"type": "string"},
        "country": {"type": "string", "description": "Land, z. B. Deutschland"},
        "vat_id": {"type": "string", "description": "USt-IdNr., z. B. DE123456789"},
        "register": {"type": "string", "description": "Registergericht und -nummer, z. B. Amtsgericht München, HRB 12345"},
        "managing_directors": {"type": "string", "description": "Geschäftsführer/Vertretungsberechtigte, kommagetrennt"},
        "phone": {"type": "string"},
        "email": {"type": "string"},
        "description": {"type": "string", "description": "1–2 Sätze: Was macht das Unternehmen?"},
    },
}

WEB_FIELDS = (*IMPRESSUM_SCHEMA["required"], "website", "impressum_url")


def _impressum_prompt() -> str:
    return (
        "Du wertest Impressums- und Webseitentexte für ein kleines CRM aus. "
        "Extrahiere die Firmenangaben des Website-Betreibers. Die Anschrift im Impressum gilt als "
        "Rechnungsadresse. Übernimm Werte nur, wenn sie im Text stehen – nichts erfinden, nichts raten; "
        "fehlende Angaben sind leere Strings. Steht im Impressum ein anderes Unternehmen als Betreiber "
        "(z. B. Muttergesellschaft), nimm dieses. "
        f"Land und Beschreibung schreibst du auf {settings.ai_language}. "
        "Antworte ausschließlich mit einem JSON-Objekt mit den Feldern: "
        + ", ".join(IMPRESSUM_SCHEMA["required"]) + "."
    )


def _digits(value: str) -> str:
    return re.sub(r"\D", "", value or "")


def _alnum(value: str) -> str:
    return re.sub(r"[^0-9a-z]", "", (value or "").lower())


def sanitize(data: dict, source_text: str | None) -> dict:
    """KI-Werte säubern. Mit Quelltext werden prüfbare Angaben gegen den Text abgeglichen."""
    clean: dict[str, str] = {}
    for key in WEB_FIELDS:
        value = data.get(key)
        if not isinstance(value, str):
            continue
        value = re.sub(r"\s+", " ", value).strip()[:300]
        if value.lower() in ("", "null", "none", "n/a", "unbekannt", "-", "keine angabe"):
            continue
        clean[key] = value
    if "vat_id" in clean:
        vat = re.sub(r"[\s.-]", "", clean["vat_id"]).upper()
        if not re.fullmatch(r"[A-Z]{2}[0-9A-Z]{8,12}", vat):
            clean.pop("vat_id")
        else:
            clean["vat_id"] = vat
    if "email" in clean and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", clean["email"], re.I):
        clean.pop("email")
    for key in ("website", "impressum_url"):
        if key in clean:
            url = clean[key] if key == "impressum_url" else normalize_website(clean[key])
            if not re.match(r"^https?://", url) or not usable_company_site(url):
                clean.pop(key)
            else:
                clean[key] = url
    if source_text is not None:
        alnum, digits = _alnum(source_text), _digits(source_text)
        if "vat_id" in clean and _alnum(clean["vat_id"]) not in alnum:
            clean.pop("vat_id")
        if "zip" in clean and _digits(clean["zip"]) and _digits(clean["zip"]) not in digits:
            clean.pop("zip")
        if "email" in clean and clean["email"].lower() not in source_text.lower():
            clean.pop("email")
        if "phone" in clean and (len(_digits(clean["phone"])) < 6 or _digits(clean["phone"])[-6:] not in digits):
            clean.pop("phone")
    return clean


def extract_from_pages(found: dict) -> dict:
    parts = []
    if found.get("impressum_text"):
        parts.append(f"=== Impressum ({found['impressum_url']}) ===\n{found['impressum_text']}")
    parts.append(
        f"=== Startseite ({found['website']}) ===\nTitel: {found['home_title']}\n"
        f"Beschreibung: {found['home_description']}\n{found['home_text']}"
    )
    text = "\n\n".join(parts)
    data = llm.chat_json(_impressum_prompt(), text, purpose="impressum", schema=IMPRESSUM_SCHEMA)
    return sanitize(data, text)


def web_lookup(name: str, domain: str, hint: str) -> tuple[dict, list[str]]:
    system = (
        "Du recherchierst im Web die offiziellen Firmenangaben für ein kleines CRM. "
        "Finde die offizielle Website und das Impressum des Unternehmens und gib die Angaben daraus zurück. "
        "Nur belegte Angaben, nichts erfinden; fehlende Werte sind leere Strings. "
        "Wenn du das Unternehmen nicht sicher identifizieren kannst, gib nur leere Strings zurück. "
        f"Land und Beschreibung schreibst du auf {settings.ai_language}. "
        "Antworte ausschließlich mit einem JSON-Objekt mit den Feldern: " + ", ".join(WEB_FIELDS) + "."
    )
    user = f"Unternehmen: {name or '(unbekannt)'}\nDomain: {domain or '(unbekannt)'}\n{hint}".strip()
    data, sources = llm.web_json(system, user, purpose="websuche")
    return sanitize(data, None), sources


# --- Ablauf -------------------------------------------------------------------------

def apply_fields(company_id: int, values: dict) -> list[str]:
    """Gefundene Werte eintragen: leere Felder und frühere KI-Werte ja, Handeingaben nie."""
    company = db.get_company(company_id)
    if company is None:
        return []
    ai_fields = {f for f in company["ai_fields"].split(",") if f}
    updates = {}
    for key, value in values.items():
        if key not in COMPANY_TEXT_FIELDS or not value:
            continue
        current = company[key] or ""
        if key == "name" and current:
            continue  # Anzeigename nie austauschen
        if not current or (key in ai_fields and current != value):
            updates[key] = value
            ai_fields.add(key)
    if values.get("website") and not company["domain"]:
        domain = domain_from_url(values["website"])
        other = db.get_company_by_domain(domain)
        if domain and (other is None or other["id"] == company_id):
            updates["domain"] = domain
    if updates:
        updates["ai_fields"] = ",".join(sorted(ai_fields))
        db.update_company(company_id, **updates)
    return [k for k in updates if k not in ("ai_fields", "domain")]


def _company_hint(company_id: int) -> str:
    contacts = db.list_contacts(company_id=company_id)[:3]
    lines = [f"Kontakt: {c['name']} <{c['email']}>".replace(" <>", "") for c in contacts if c["name"] or c["email"]]
    return "\n".join(lines)


def run(company_id: int) -> None:
    """Eine Firma recherchieren. Fehler landen im Status der Firma."""
    company = db.get_company(company_id)
    if company is None:
        return
    name = company["name"] or company["legal_name"]
    website = company["website"] or (normalize_website(company["domain"]) if company["domain"] else "")
    notes: list[str] = []
    values: dict = {}
    found: dict | None = None
    web_used = False
    try:
        if website:
            try:
                found = find_impressum(website)
            except FetchError as exc:
                notes.append(tr("Website nicht erreichbar", "Website unreachable") + f" ({exc})")
        if (not found or not found["impressum_text"]) and llm.enabled() and settings.ai_web_search and (name or website):
            web_used = True
            web, sources = web_lookup(name, domain_from_url(website) if website else "", _company_hint(company_id))
            new_site = web.get("impressum_url") or web.get("website")
            if new_site and (not found or not found["impressum_text"]):
                try:
                    candidate = find_impressum(web.get("website") or new_site)
                    if web.get("impressum_url") and not candidate["impressum_text"]:
                        final, html = fetch(web["impressum_url"])
                        text = page_text(html)
                        if looks_like_impressum(text):
                            candidate["impressum_url"], candidate["impressum_text"] = final, text
                    if candidate["impressum_text"] or not found:
                        found = candidate
                except FetchError as exc:
                    notes.append(tr("Gefundene Website nicht erreichbar", "Website found but unreachable") + f" ({exc})")
            if not found or not found["impressum_text"]:
                values.update(web)
                if any(web.get(k) for k in ("street", "legal_name", "vat_id")):
                    notes.append(tr("Angaben aus der Websuche – bitte prüfen", "Details from web search – please check"))
                if sources:
                    notes.append(tr("Quellen", "Sources") + ": " + ", ".join(sources[:3]))
        if found:
            values.setdefault("website", found["website"])
            if found["impressum_url"]:
                values["impressum_url"] = found["impressum_url"]
            if llm.enabled():
                values.update({k: v for k, v in extract_from_pages(found).items() if v})
            elif found["home_description"]:
                values.setdefault("description", found["home_description"])
            if not found["impressum_text"]:
                notes.append(tr("Kein Impressum gefunden", "No Impressum found"))
        elif not website and not web_used:
            notes.append(tr("Keine Website bekannt", "No website known")
                         + ("" if llm.enabled() else tr(" – KI nicht konfiguriert", " – AI not configured")))
        if not llm.enabled() and found:
            notes.append(tr("KI nicht konfiguriert – nur Website/Impressum-Link übernommen",
                            "AI not configured – only website/Impressum link taken over"))
        changed = apply_fields(company_id, values)
        if changed:
            notes.insert(0, tr(f"{len(changed)} Feld(er) ergänzt", f"{len(changed)} field(s) filled in"))
        elif not notes:
            notes.append(tr("Nichts Neues gefunden", "Nothing new found"))
        db.finish_enrichment(company_id, "done", " · ".join(notes))
    except llm.LLMError as exc:
        attempts = (db.get_company(company_id) or {"enrich_attempts": 99})["enrich_attempts"]
        if exc.transient and attempts < 3:
            db.finish_enrichment(company_id, "pending", f"{exc}" + tr(" – neuer Versuch folgt", " – will retry"),
                                 retry_in_minutes=5 * attempts)
        else:
            db.finish_enrichment(company_id, "failed", str(exc))
    except Exception as exc:  # noqa: BLE001
        log.exception("Recherche für Firma %s fehlgeschlagen", company_id)
        db.finish_enrichment(company_id, "failed", tr("Interner Fehler", "Internal error") + f": {exc.__class__.__name__}")
