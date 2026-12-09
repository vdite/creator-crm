"""Weboberfläche, Import-Endpunkte und Hintergrund-Worker."""
import base64
import csv
import io
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlparse
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import VERSION, crm, db, i18n, ingest
from .config import settings
from .i18n import tr
from .mailparse import EMAIL_RE
from .worker import worker

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("crm")

BASE = Path(__file__).parent
templates = Jinja2Templates(directory=BASE / "templates")
CSRF_TOKEN = secrets.token_urlsafe(32)
MAX_MAIL_BYTES = 25 * 1024 * 1024
PUBLIC_PATHS = {"/healthz", "/api/inbound"}


def status_label(status: str) -> str:
    labels = {
        "idle": tr("nicht recherchiert", "not researched"),
        "pending": tr("Recherche geplant", "research scheduled"),
        "running": tr("recherchiert gerade …", "researching …"),
        "done": tr("recherchiert", "researched"),
        "failed": tr("Recherche fehlgeschlagen", "research failed"),
    }
    return labels.get(status, status)


def _date_format() -> str:
    return tr("%d.%m.%Y", "%Y-%m-%d")


def _local(value: str | None, fmt: str | None = None) -> str:
    if not value:
        return ""
    fmt = fmt or _date_format() + " %H:%M"
    try:
        dt = datetime.strptime(value[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return value
    return dt.astimezone(ZoneInfo(settings.tz)).strftime(fmt)


def _safe_url(value: str | None) -> str:
    value = (value or "").strip()
    return value if urlparse(value).scheme in ("http", "https") else ""


templates.env.filters["local"] = _local
templates.env.filters["localdate"] = lambda v: _local(v, _date_format())
templates.env.filters["taglist"] = lambda v: [t.strip() for t in (v or "").split(",") if t.strip()]
templates.env.filters["safe_url"] = _safe_url
templates.env.filters["hostname"] = lambda v: (urlparse(v or "").hostname or v or "").removeprefix("www.")
templates.env.globals["status_label"] = status_label
templates.env.globals["tr"] = tr
templates.env.globals["lang"] = i18n.language
templates.env.globals["app_version"] = VERSION


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()
    lang = i18n.resolve(settings.language, db.get_state, db.set_state, db.has_data)
    log.info("Creator CRM Version %s, Sprache %s", VERSION, lang)
    worker.start()
    if not settings.basic_auth_user:
        log.warning("Weboberfläche läuft ohne BASIC_AUTH_USER/BASIC_AUTH_PASSWORD")
    if not settings.ai_enabled:
        log.info("OPENROUTER_API_KEY nicht gesetzt – KI-Funktionen sind aus")
    if settings.imap_enabled:
        if settings.allowed_senders:
            log.info("Postfach %s wird alle %ss abgerufen", settings.imap_user, settings.imap_poll_seconds)
        else:
            log.warning("IMAP ist eingerichtet, aber ALLOWED_SENDERS ist leer – Mails werden abgelehnt")
    yield
    worker.stop()


app = FastAPI(title="Creator CRM", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")


def _basic_auth_ok(request: Request) -> bool:
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Basic "):
        return False
    try:
        user, _, pw = base64.b64decode(auth[6:]).decode().partition(":")
    except Exception:  # noqa: BLE001
        return False
    return secrets.compare_digest(user.encode(), settings.basic_auth_user.encode()) and \
        secrets.compare_digest(pw.encode(), settings.basic_auth_password.encode())


def _same_origin(origin: str, request: Request) -> bool:
    """Formular kommt von dieser App: BASE_URL oder die Adresse, über die sie gerade aufgerufen wird
    (z. B. localhost vs. 127.0.0.1). Fremde Seiten haben einen anderen Host und fallen raus."""
    parsed = urlparse(origin)
    allowed = {(urlparse(str(request.base_url)).scheme, request.headers.get("host", "").lower())}
    if settings.base_url:
        base = urlparse(settings.base_url)
        allowed.add((base.scheme, base.netloc.lower()))
    forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
    forwarded_host = request.headers.get("x-forwarded-host", "").split(",")[0].strip().lower()
    if forwarded_proto and forwarded_host:
        allowed.add((forwarded_proto, forwarded_host))
    return (parsed.scheme, parsed.netloc.lower()) in allowed


@app.middleware("http")
async def security(request: Request, call_next):
    path = request.url.path
    if path not in PUBLIC_PATHS:
        if settings.basic_auth_user and not _basic_auth_ok(request):
            return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="Creator CRM"'})
        # Zusätzlicher Origin-Schutz; alle Formulare prüfen außerdem ein CSRF-Token.
        if request.method == "POST":
            origin = request.headers.get("origin")
            if origin and not _same_origin(origin, request):
                return PlainTextResponse(tr("Cross-Origin-Request abgelehnt", "Cross-origin request rejected"), status_code=403)
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'",
    )
    return response


def render(request: Request, name: str, **ctx) -> HTMLResponse:
    ctx.setdefault("msg", request.query_params.get("msg", ""))
    ctx.setdefault("error", request.query_params.get("error", ""))
    ctx["csrf"] = CSRF_TOKEN
    return templates.TemplateResponse(request, name, ctx)


def _redirect(path: str, msg: str = "", error: str = "") -> RedirectResponse:
    if msg:
        path += ("&" if "?" in path else "?") + f"msg={quote(msg)}"
    if error:
        path += ("&" if "?" in path else "?") + f"error={quote(error)}"
    return RedirectResponse(path, status_code=303)


def _require_csrf(csrf_token: str = Form("")) -> None:
    if not secrets.compare_digest(csrf_token, CSRF_TOKEN):
        raise HTTPException(403, tr("Ungültiges CSRF-Token – Seite neu laden und nochmal versuchen",
                                   "Invalid CSRF token – reload the page and try again"))


def _local_path(value: str, default: str) -> str:
    return value if value.startswith("/") and not value.startswith("//") else default


def _invalid_email() -> str:
    return tr("Die E-Mail-Adresse sieht ungültig aus", "The email address looks invalid")


def _not_found(what: str) -> HTTPException:
    return HTTPException(404, tr(f"{what} nicht gefunden", f"{what} not found"))


def _company_label(company) -> str:
    if company is None:
        return ""
    return company["name"] or company["legal_name"] or company["domain"] or ""


def _clean(value: str, limit: int = 200) -> str:
    return " ".join((value or "").split())[:limit]


@app.get("/healthz", response_class=PlainTextResponse)
def healthz() -> str:
    return "ok"


# --- Kontakte -------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
def contacts_page(request: Request, q: str = "", tag: str = ""):
    return render(request, "contacts.html", active="contacts", contacts=db.list_contacts(q, tag),
                  q=q, tag=tag, tags=db.all_tags())


@app.get("/contacts/new", response_class=HTMLResponse)
def contact_new_page(request: Request):
    return render(request, "contact.html", active="contacts", contact=None, company=None,
                  companies=db.list_companies(), activities=[], company_label="")


@app.post("/contacts/new", dependencies=[Depends(_require_csrf)])
def contact_create(name: str = Form(""), email: str = Form(""), phone: str = Form(""),
                   position: str = Form(""), company: str = Form(""), website: str = Form(""),
                   tags: str = Form(""), notes: str = Form("")):
    email = email.strip().lower()
    if email and not EMAIL_RE.fullmatch(email):
        return _redirect("/contacts/new", error=_invalid_email())
    if not name.strip() and not email:
        return _redirect("/contacts/new", error=tr("Bitte mindestens Name oder E-Mail angeben",
                                                     "Please enter at least a name or an email address"))
    existing = db.get_contact_by_email(email)
    if existing is not None:
        return _redirect(f"/contacts/{existing['id']}", msg=tr("Diesen Kontakt gibt es schon", "This contact already exists"))
    company_id = None
    if company.strip() or website.strip() or email:
        company_id = crm.find_or_create_company(email=email, name=_clean(company, 120), website=website.strip(),
                                                auto=False)
    contact_id = db.create_contact(
        name=_clean(name, 120), email=email, phone=_clean(phone, 40), position=_clean(position, 120),
        company_id=company_id, tags=crm.normalize_tags(tags), notes=notes.strip(), source="manual",
    )
    worker.wake()
    return _redirect(f"/contacts/{contact_id}", msg=tr("Kontakt angelegt", "Contact created"))


@app.get("/contacts/{contact_id}", response_class=HTMLResponse)
def contact_page(request: Request, contact_id: int):
    contact = db.get_contact(contact_id)
    if contact is None:
        raise _not_found(tr("Kontakt", "Contact"))
    company = db.get_company(contact["company_id"])
    return render(request, "contact.html", active="contacts", contact=contact, company=company,
                  company_label=_company_label(company), billing=crm.billing_block(company),
                  companies=db.list_companies(), activities=db.list_activities(contact_id))


@app.post("/contacts/{contact_id}", dependencies=[Depends(_require_csrf)])
def contact_update(contact_id: int, name: str = Form(""), email: str = Form(""), phone: str = Form(""),
                   position: str = Form(""), company: str = Form(""), tags: str = Form(""),
                   notes: str = Form("")):
    contact = db.get_contact(contact_id)
    if contact is None:
        raise _not_found(tr("Kontakt", "Contact"))
    email = email.strip().lower()
    if email and not EMAIL_RE.fullmatch(email):
        return _redirect(f"/contacts/{contact_id}", error=_invalid_email())
    other = db.get_contact_by_email(email)
    if other is not None and other["id"] != contact_id:
        return _redirect(f"/contacts/{contact_id}", error=tr(f"{email} gehört schon zu einem anderen Kontakt",
                                                                     f"{email} already belongs to another contact"))
    company_id = contact["company_id"]
    company_name = _clean(company, 120)
    if company_name != _company_label(db.get_company(company_id)):
        company_id = crm.find_or_create_company(
            email=email, name=company_name, auto=False, explicit=True) if company_name else None
    db.update_contact(
        contact_id, name=_clean(name, 120), email=email, phone=_clean(phone, 40),
        position=_clean(position, 120), company_id=company_id, tags=crm.normalize_tags(tags),
        notes=notes.strip(),
    )
    worker.wake()
    return _redirect(f"/contacts/{contact_id}", msg=tr("Gespeichert", "Saved"))


@app.post("/contacts/{contact_id}/delete", dependencies=[Depends(_require_csrf)])
def contact_delete(contact_id: int):
    db.delete_contact(contact_id)
    return _redirect("/", msg=tr("Kontakt gelöscht", "Contact deleted"))


@app.post("/contacts/{contact_id}/notes", dependencies=[Depends(_require_csrf)])
def note_add(contact_id: int, body: str = Form("")):
    if db.get_contact(contact_id) is None:
        raise _not_found(tr("Kontakt", "Contact"))
    if body.strip():
        db.add_activity(contact_id, "note", body=body.strip()[:20000])
    return _redirect(f"/contacts/{contact_id}")


@app.post("/activities/{activity_id}/delete", dependencies=[Depends(_require_csrf)])
def activity_delete(activity_id: int):
    activity = db.get_activity(activity_id)
    if activity is None:
        raise HTTPException(404, tr("Eintrag nicht gefunden", "Entry not found"))
    db.delete_activity(activity_id)
    return _redirect(f"/contacts/{activity['contact_id']}", msg=tr("Eintrag gelöscht", "Entry deleted"))


# --- Firmen ---------------------------------------------------------------------

@app.get("/companies", response_class=HTMLResponse)
def companies_page(request: Request, q: str = ""):
    return render(request, "companies.html", active="companies", companies=db.list_companies(q), q=q)


@app.post("/companies/new", dependencies=[Depends(_require_csrf)])
def company_create(name: str = Form(""), website: str = Form("")):
    if not name.strip() and not website.strip():
        return _redirect("/companies", error=tr("Bitte Name oder Website angeben", "Please enter a name or website"))
    company_id = crm.find_or_create_company(name=_clean(name, 120), website=website.strip(), auto=False)
    if company_id is None:
        return _redirect("/companies", error=tr("Die Website sieht ungültig aus", "The website looks invalid"))
    worker.wake()
    return _redirect(f"/companies/{company_id}", msg=tr("Firma angelegt – die Recherche läuft im Hintergrund",
                                                                 "Company created – research is running in the background"))


@app.get("/companies/{company_id}", response_class=HTMLResponse)
def company_page(request: Request, company_id: int):
    company = db.get_company(company_id)
    if company is None:
        raise _not_found(tr("Firma", "Company"))
    return render(request, "company.html", active="companies", company=company,
                  billing=crm.billing_block(company), contacts=db.list_contacts(company_id=company_id),
                  ai_fields=company["ai_fields"].split(","))


@app.post("/companies/{company_id}", dependencies=[Depends(_require_csrf)])
async def company_update(request: Request, company_id: int):
    if db.get_company(company_id) is None:
        raise _not_found(tr("Firma", "Company"))
    form = await request.form()
    crm.save_company_form(company_id, {k: str(v)[:5000] for k, v in form.items() if k != "csrf_token"})
    return _redirect(f"/companies/{company_id}", msg=tr("Gespeichert", "Saved"))


@app.post("/companies/{company_id}/enrich", dependencies=[Depends(_require_csrf)])
def company_enrich(company_id: int, next: str = Form("")):
    if db.get_company(company_id) is None:
        raise _not_found(tr("Firma", "Company"))
    db.queue_enrichment(company_id)
    worker.wake()
    return _redirect(_local_path(next, f"/companies/{company_id}"), msg=tr("Recherche gestartet", "Research started"))


@app.post("/companies/{company_id}/delete", dependencies=[Depends(_require_csrf)])
def company_delete(company_id: int):
    db.delete_company(company_id)
    return _redirect("/companies", msg=tr("Firma gelöscht – die Kontakte bleiben erhalten",
                                            "Company deleted – its contacts were kept"))


@app.get("/api/companies/{company_id}/status")
def company_status(company_id: int):
    company = db.get_company(company_id)
    if company is None:
        raise _not_found(tr("Firma", "Company"))
    return {"status": company["enrich_status"], "note": company["enrich_note"]}


# --- Import -----------------------------------------------------------------------

def _result_redirect(results: list[ingest.Result]) -> RedirectResponse:
    ok = [r for r in results if r.status == "ok"]
    if len(results) == 1 and ok:
        return _redirect(f"/contacts/{ok[0].contact_id}", msg=ok[0].detail)
    if len(results) == 1 and results[0].status == "duplicate":
        return _redirect("/import", msg=results[0].detail)
    failed = [r for r in results if r.status not in ("ok", "duplicate")]
    msg = tr(f"{len(ok)} von {len(results)} Mail(s) übernommen", f"{len(ok)} of {len(results)} email(s) imported")
    return _redirect("/import", msg=msg, error=" · ".join(r.detail for r in failed[:3]))


@app.get("/import", response_class=HTMLResponse)
def import_page(request: Request):
    return render(request, "import.html", active="import", imap_enabled=settings.imap_enabled,
                  imap_user=settings.crm_address, allowed=settings.allowed_senders,
                  inbound=bool(settings.inbound_token), ai=settings.ai_enabled)


@app.post("/import/eml", dependencies=[Depends(_require_csrf)])
async def import_eml(files: list[UploadFile] = File(...)):
    results = []
    for upload in files[:20]:
        raw = await upload.read(MAX_MAIL_BYTES + 1)
        if not raw:
            continue
        if len(raw) > MAX_MAIL_BYTES:
            results.append(ingest.Result("error", f"{upload.filename}: " + tr("Datei zu groß", "file too large")))
            continue
        results.append(ingest.process_raw(raw, "upload", trusted=True))
    if not results:
        return _redirect("/import", error=tr("Keine Datei ausgewählt", "No file selected"))
    worker.wake()
    return _result_redirect(results)


@app.post("/import/text", dependencies=[Depends(_require_csrf)])
def import_text(text: str = Form("")):
    if not text.strip():
        return _redirect("/import", error=tr("Bitte Text einfügen", "Please paste some text"))
    result = ingest.process_text(text[:200000])
    worker.wake()
    return _result_redirect([result])


@app.post("/api/inbound")
async def inbound(request: Request):
    """Webhook für rohe Mails (z. B. Cloudflare Email Worker): Authorization: Bearer <INBOUND_TOKEN>."""
    if not settings.inbound_token:
        raise HTTPException(404)
    auth = request.headers.get("authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if not token or not secrets.compare_digest(token.encode(), settings.inbound_token.encode()):
        raise HTTPException(401, tr("Ungültiges Token", "Invalid token"))
    if int(request.headers.get("content-length") or 0) > MAX_MAIL_BYTES:
        raise HTTPException(413, tr("Mail zu groß", "Email too large"))
    raw = await request.body()
    if not raw or len(raw) > MAX_MAIL_BYTES:
        raise HTTPException(400, tr("Leere oder zu große Mail", "Empty or too large email"))
    result = ingest.process_raw(raw, "webhook")
    worker.wake()
    return JSONResponse({"status": result.status, "detail": result.detail, "contact_id": result.contact_id})


# --- Status & Export ----------------------------------------------------------------

@app.get("/status", response_class=HTMLResponse)
def status_page(request: Request):
    return render(
        request, "status.html", active="status",
        cfg=settings, usage=db.usage_summary(30), counts=db.enrichment_counts(),
        imap_last_poll=db.get_state("imap_last_poll"), imap_last_error=db.get_state("imap_last_error"),
        inbound=db.list_inbound(50),
    )


@app.post("/status/poll", dependencies=[Depends(_require_csrf)])
def status_poll():
    if not settings.imap_enabled:
        return _redirect("/status", error=tr("IMAP ist nicht eingerichtet", "IMAP is not set up"))
    worker.poll_now()
    return _redirect("/status", msg=tr("Abruf gestartet – Seite in ein paar Sekunden neu laden",
                                               "Fetching started – reload the page in a few seconds"))


def _csv_columns() -> list:
    return [
        ("Name", lambda c, co: c["name"]), (tr("E-Mail", "Email"), lambda c, co: c["email"]),
        (tr("Telefon", "Phone"), lambda c, co: c["phone"]), ("Position", lambda c, co: c["position"]),
        ("Tags", lambda c, co: c["tags"]), (tr("Notizen", "Notes"), lambda c, co: c["notes"]),
        (tr("Firma", "Company"), lambda c, co: co["name"] if co else ""),
        (tr("Firmierung", "Legal name"), lambda c, co: co["legal_name"] if co else ""),
        (tr("Straße", "Street"), lambda c, co: co["street"] if co else ""),
        (tr("PLZ", "Postal code"), lambda c, co: co["zip"] if co else ""),
        (tr("Ort", "City"), lambda c, co: co["city"] if co else ""),
        (tr("Land", "Country"), lambda c, co: co["country"] if co else ""),
        (tr("USt-IdNr.", "VAT ID"), lambda c, co: co["vat_id"] if co else ""),
        (tr("Handelsregister", "Commercial register"), lambda c, co: co["register"] if co else ""),
        (tr("Geschäftsführung", "Managing directors"), lambda c, co: co["managing_directors"] if co else ""),
        ("Website", lambda c, co: co["website"] if co else ""),
        (tr("Angelegt", "Created"), lambda c, co: _local(c["created_at"], _date_format())),
    ]


def _csv_cell(value) -> str:
    value = "" if value is None else str(value)
    # Schutz vor Formel-Injektion in Excel/LibreOffice
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


@app.get("/export.csv")
def export_csv():
    companies = {co["id"]: co for co in db.list_companies()}
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";")
    columns = _csv_columns()
    writer.writerow([name for name, _ in columns])
    for c in db.list_contacts():
        co = companies.get(c["company_id"])
        writer.writerow([_csv_cell(fn(c, co)) for _, fn in columns])
    filename = tr("kontakte", "contacts") + f"-{datetime.now(ZoneInfo(settings.tz)):%Y-%m-%d}.csv"
    return Response(
        "﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
