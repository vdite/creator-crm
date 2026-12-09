import os
import re
import tempfile
import unittest
from html import unescape
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import db, i18n, ingest, main
from app.config import Settings, settings

# Deutsche Wörter, die auf einer englischen Seite nicht vorkommen dürfen
GERMAN = re.compile(
    r"\b(Kontakte?|Firmen?|Speichern|löschen|Rechnungsadresse|Suchen|Notiz|Verlauf|Postfach|"
    r"Recherche|zurücksetzen|Übernehmen|Anlegen|Bearbeiten|Kopieren|Eingang|Absender|Betreff|"
    r"Telefon|Ohne|Noch|nicht|und|oder|mit)\b"
)


def visible_text(html: str) -> str:
    html = re.sub(r"<(script|style)\b.*?</\1>", " ", html, flags=re.S)
    attrs = " ".join(re.findall(r'(?:placeholder|title|aria-label|data-confirm|data-copied|data-copy-failed)="([^"]*)"', html))
    return unescape(re.sub(r"<[^>]+>", " ", html) + " " + attrs)


class LanguageSetup(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        settings.data_dir = self.tempdir.name
        settings.db_path = f"{self.tempdir.name}/crm.db"
        settings.openrouter_api_key = ""
        settings.allowed_senders = ["creator@example.com"]
        settings.basic_auth_user = ""
        settings.imap_host, settings.imap_user, settings.imap_password = "imap.example.com", "crm@example.com", "x"
        self.addCleanup(setattr, settings, "imap_host", "")
        self.addCleanup(i18n.set_language, "de")
        db.init_db()
        self.client = TestClient(main.app)


class ParseAndResolveTests(LanguageSetup):
    def test_parse(self):
        self.assertEqual(i18n.parse("DE"), "de")
        self.assertEqual(i18n.parse("en_US.UTF-8"), "en")
        self.assertEqual(i18n.parse("de:en"), "de")
        self.assertEqual(i18n.parse(""), "")
        with self.assertRaises(ValueError):
            i18n.parse("fr")

    def test_new_installation_starts_english_and_remembers(self):
        self.assertEqual(i18n.resolve("", db.get_state, db.set_state, db.has_data), "en")
        db.create_contact(name="Max", email="max@example.com")
        # Gespeicherte Wahl bleibt, auch wenn inzwischen Daten da sind
        self.assertEqual(i18n.resolve("", db.get_state, db.set_state, db.has_data), "en")

    def test_existing_installation_stays_german(self):
        db.create_contact(name="Max", email="max@example.com")
        self.assertEqual(i18n.resolve("", db.get_state, db.set_state, db.has_data), "de")

    def test_configured_language_wins(self):
        db.create_contact(name="Max", email="max@example.com")
        self.assertEqual(i18n.resolve("en", db.get_state, db.set_state, db.has_data), "en")
        self.assertEqual(i18n.language(), "en")

    def test_ai_language_follows_ui_language(self):
        settings.ai_language_setting = ""
        i18n.set_language("en")
        self.assertEqual(settings.ai_language, "English")
        i18n.set_language("de")
        self.assertEqual(settings.ai_language, "Deutsch")
        settings.ai_language_setting = "Español"
        self.addCleanup(setattr, settings, "ai_language_setting", "")
        self.assertEqual(settings.ai_language, "Español")

    def test_language_and_placeholder_password_are_checked_at_start(self):
        with patch.dict(os.environ, {"LANGUAGE": "fr"}):
            with self.assertRaises(ValueError):
                Settings()
        with patch.dict(os.environ, {"BASIC_AUTH_USER": "admin", "BASIC_AUTH_PASSWORD": "CHANGE-ME"}):
            with self.assertRaises(ValueError) as ctx:
                Settings()
        self.assertIn("BASIC_AUTH_PASSWORD", str(ctx.exception))
        # Platzhalter in eckigen Klammern aus dem YAML-Generator
        for name in ("BASIC_AUTH_PASSWORD", "OPENROUTER_API_KEY", "IMAP_PASSWORD", "INBOUND_TOKEN"):
            env = {"BASIC_AUTH_USER": "admin", "BASIC_AUTH_PASSWORD": "s3cret", name: "[HIER-WERT-EINTRAGEN]"}
            with self.subTest(name=name), patch.dict(os.environ, env):
                with self.assertRaises(ValueError) as ctx:
                    Settings()
                self.assertIn(name, str(ctx.exception))
        with patch.dict(os.environ, {"LANGUAGE": "de", "BASIC_AUTH_USER": "admin", "BASIC_AUTH_PASSWORD": "s3cret"}):
            self.assertEqual(Settings().language, "de")


class EnglishPageTests(LanguageSetup):
    def setUp(self):
        super().setUp()
        i18n.set_language("en")
        company_id = db.create_company(name="Acme", domain="acme.example", website="https://acme.example",
                                       street="Main Street 1", zip="12345", city="Springfield",
                                       vat_id="DE123456789", enrich_status="done", ai_fields="street")
        self.contact_id = db.create_contact(name="Jane Doe", email="jane@acme.example", company_id=company_id,
                                            source="email")
        db.add_activity(self.contact_id, "email", subject="Hello", summary="Wants a product test.", body="Hi")
        db.add_activity(self.contact_id, "note", body="Called")
        db.log_inbound("imap", "<m@x>", "jane@acme.example", "Hello", "ok", "New contact: Jane Doe", self.contact_id)
        self.company_id = company_id

    def test_all_pages_are_english(self):
        pages = ["/", "/?q=nothing", "/contacts/new", f"/contacts/{self.contact_id}", "/companies",
                 f"/companies/{self.company_id}", "/import", "/status"]
        for url in pages:
            with self.subTest(url=url):
                r = self.client.get(url)
                self.assertEqual(r.status_code, 200)
                self.assertIn('<html lang="en">', r.text)
                leftovers = sorted(set(GERMAN.findall(visible_text(r.text))))
                self.assertEqual(leftovers, [], f"German text on {url}")

    def test_dates_and_billing_block_in_english(self):
        page = self.client.get(f"/contacts/{self.contact_id}").text
        self.assertRegex(page, r"created \d{4}-\d{2}-\d{2}")
        self.assertIn("VAT ID: DE123456789", unescape(page))
        self.assertIn(">AI<", page)

    def test_flash_messages_and_csv_in_english(self):
        r = self.client.post("/contacts/new", data={"csrf_token": main.CSRF_TOKEN, "name": "John"},
                             follow_redirects=False)
        self.assertIn("msg=Contact%20created", r.headers["location"])
        csv = self.client.get("/export.csv")
        self.assertIn("Name;Email;Phone", csv.text)
        self.assertIn("contacts-", csv.headers["content-disposition"])

    def test_imported_mail_messages_in_english(self):
        result = ingest.process_text("From: Max Example <max@brand.example>\nSubject: Collab\n\nHi there")
        self.assertEqual(result.status, "ok")
        self.assertTrue(result.detail.startswith("New contact"), result.detail)


class GermanPageTests(LanguageSetup):
    def test_pages_stay_german(self):
        r = self.client.get("/")
        self.assertIn('<html lang="de">', r.text)
        self.assertIn("Noch keine Kontakte", r.text)
        db.log_inbound("imap", "<x@y>", "a@b.example", "Test", "rejected", "nicht erlaubt")
        status = self.client.get("/status").text
        self.assertIn("Jetzt abrufen", status)
        self.assertIn(">abgelehnt<", status)
        self.assertNotIn(">rejected<", status)


if __name__ == "__main__":
    unittest.main()
