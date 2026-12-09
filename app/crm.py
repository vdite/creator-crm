"""Kontakte und Firmen zusammenführen."""
from . import db, enrich
from .i18n import tr

CONTACT_FORM_FIELDS = ("name", "email", "phone", "position", "tags", "notes")
COMPANY_FORM_FIELDS = (
    "name", "legal_name", "website", "description", "street", "zip", "city", "country", "vat_id",
    "register", "managing_directors", "phone", "email", "impressum_url", "notes",
)


def normalize_tags(*values: str | list[str]) -> str:
    seen: dict[str, str] = {}
    for value in values:
        items = value if isinstance(value, list) else (value or "").split(",")
        for tag in items:
            tag = " ".join(str(tag).split()).strip("#")[:30]
            if tag and tag.lower() not in seen:
                seen[tag.lower()] = tag
    return ", ".join(seen.values())


def pretty_domain_name(domain: str) -> str:
    base = domain.split(".")[0]
    return base.replace("-", " ").title() if base else domain


def find_or_create_company(*, email: str = "", name: str = "", website: str = "",
                           auto: bool = True, explicit: bool = False) -> int | None:
    """Firma per Domain oder Name finden, sonst anlegen und Recherche einplanen.

    auto=True: Werte stammen aus Mail/KI und dürfen später von der Recherche verfeinert werden.
    explicit=True: Der Name wurde bewusst eingetippt – er zählt, nicht die Mail-Domain.
    """
    name = (name or "").strip()
    site = enrich.normalize_website(website) if website and enrich.usable_company_site(website) else ""
    domain = enrich.domain_from_url(site) if site else enrich.company_domain_for_email(email)
    company = db.get_company_by_name(name) if name and not auto else None
    if company is None and domain and not explicit:
        company = db.get_company_by_domain(domain)
    if company is None and name and auto:
        company = db.get_company_by_name(name)
    if company is not None:
        if domain and not company["domain"] and db.get_company_by_domain(domain) is None:
            db.update_company(company["id"], domain=domain, website=company["website"] or f"https://{domain}")
        if name and not company["name"]:
            db.update_company(company["id"], name=name)
        if company["enrich_status"] == "idle":
            db.queue_enrichment(company["id"])
        return company["id"]
    if domain and db.get_company_by_domain(domain) is not None:
        domain, site = "", ""  # Domain gehört schon einer anderen Firma
    if not domain and not name:
        return None
    website_value = site or (f"https://{domain}" if domain else "")
    ai_fields = []
    if auto and name:
        ai_fields.append("name")
    if website_value and (auto or not site):  # aus der Mail-Domain abgeleitet
        ai_fields.append("website")
    company_id = db.create_company(
        name=name or (pretty_domain_name(domain) if domain else ""),
        domain=domain or None,
        website=website_value,
        ai_fields=",".join(ai_fields),
    )
    db.queue_enrichment(company_id)
    return company_id


def upsert_contact(*, name: str = "", email: str = "", phone: str = "", position: str = "",
                   tags: str = "", company_id: int | None = None, source: str = "email") -> tuple[int, bool]:
    """Kontakt per E-Mail finden und leere Felder ergänzen, sonst neu anlegen."""
    email = (email or "").strip().lower()
    existing = db.get_contact_by_email(email) if email else None
    if existing is None and not email and name:
        # Ohne Adresse nur zusammenführen, wenn Name und Firma eindeutig passen
        for row in db.list_contacts(company_id=company_id) if company_id else []:
            if row["name"].lower() == name.lower() and not row["email"]:
                existing = row
                break
    if existing is None:
        contact_id = db.create_contact(
            name=name, email=email, phone=phone, position=position,
            tags=normalize_tags(tags), company_id=company_id, source=source,
        )
        return contact_id, True
    updates = {}
    for key, value in (("name", name), ("phone", phone), ("position", position)):
        if value and not existing[key]:
            updates[key] = value
    if company_id and not existing["company_id"]:
        updates["company_id"] = company_id
    merged = normalize_tags(existing["tags"], tags)
    if merged != existing["tags"]:
        updates["tags"] = merged
    if updates:
        db.update_contact(existing["id"], **updates)
    return existing["id"], False


def save_company_form(company_id: int, form: dict) -> None:
    """Handeingaben speichern; geänderte Felder sind ab jetzt vor der KI geschützt."""
    company = db.get_company(company_id)
    if company is None:
        return
    ai_fields = {f for f in company["ai_fields"].split(",") if f}
    updates = {}
    for key in COMPANY_FORM_FIELDS:
        if key not in form:
            continue
        value = " ".join(str(form[key]).split()) if key not in ("notes", "description") else str(form[key]).strip()
        if key == "website" and value:
            value = enrich.normalize_website(value)
        if key == "impressum_url" and value and not value.lower().startswith(("http://", "https://")):
            value = "https://" + value
        if value != (company[key] or ""):
            updates[key] = value
            ai_fields.discard(key)
    if "website" in updates and updates["website"]:
        domain = enrich.domain_from_url(updates["website"])
        other = db.get_company_by_domain(domain) if domain else None
        if domain and (other is None or other["id"] == company_id):
            updates["domain"] = domain
    if updates:
        updates["ai_fields"] = ",".join(sorted(ai_fields))
        db.update_company(company_id, **updates)


def billing_block(company) -> str:
    """Rechnungsadresse zum Kopieren."""
    if company is None or not (company["street"] or company["city"]):
        return ""
    lines = [company["legal_name"] or company["name"], company["street"],
             " ".join(p for p in (company["zip"], company["city"]) if p)]
    if company["country"] and company["country"].lower() not in ("deutschland", "germany", "de"):
        lines.append(company["country"])
    if company["vat_id"]:
        lines.append(tr("USt-IdNr.", "VAT ID") + f": {company['vat_id']}")
    return "\n".join(line for line in lines if line)
