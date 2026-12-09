import re
import tempfile
import unittest
from email.message import EmailMessage
from html import unescape
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import db, ingest, llm, main
from app.config import settings


def forwarded_mail(sender="creator@gmail.com", msgid="<fw1@test>"):
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "crm@creator.de"
    msg["Subject"] = "Fwd: Kooperationsanfrage"
    msg["Message-ID"] = msgid
    msg.set_content(
        "#Kooperation\n\n---------- Forwarded message ---------\n"
        "From: Max Mustermann <max@marke-xy.de>\nDate: Mon, 3 Nov 2025 10:00:00 +0100\n"
        "Subject: Kooperationsanfrage\nTo: creator@gmail.com\n\n"
        "Hallo, wir planen eine Kampagne im Dezember.\n\nMax Mustermann\nMarke XY GmbH\nTel. 089 1234567\n"
    )
    return msg.as_bytes()


class PageTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        settings.data_dir = self.tempdir.name
        settings.db_path = f"{self.tempdir.name}/crm.db"
        settings.openrouter_api_key = ""
        settings.allowed_senders = ["creator@gmail.com"]
        settings.own_addresses = ["crm@creator.de"]
        settings.inbound_token = "geheim"
        settings.basic_auth_user = ""
        db.init_db()
        self.client = TestClient(main.app)
        self.csrf = main.CSRF_TOKEN

    def post(self, url, data=None, **kw):
        data = {"csrf_token": self.csrf, **(data or {})}
        return self.client.post(url, data=data, follow_redirects=False, **kw)

    def test_create_contact_creates_company_from_domain(self):
        r = self.post("/contacts/new", {"name": "Max Mustermann", "email": "Max@Marke-XY.de", "tags": "Kooperation, #PR"})
        self.assertEqual(r.status_code, 303)
        contact = db.get_contact_by_email("max@marke-xy.de")
        self.assertEqual(contact["tags"], "Kooperation, PR")
        company = db.get_company(contact["company_id"])
        self.assertEqual(company["domain"], "marke-xy.de")
        self.assertEqual(company["enrich_status"], "pending")
        page = self.client.get(f"/contacts/{contact['id']}")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Recherche geplant", page.text)
        self.assertIn('data-poll="/api/companies/', page.text)
        self.assertEqual(self.client.get(f"/api/companies/{company['id']}/status").json()["status"], "pending")

    def test_freemail_contact_has_no_company(self):
        self.post("/contacts/new", {"name": "Lisa", "email": "lisa@gmail.com"})
        self.assertIsNone(db.get_contact_by_email("lisa@gmail.com")["company_id"])

    def test_duplicate_email_redirects_to_existing(self):
        self.post("/contacts/new", {"email": "a@marke.de"})
        r = self.post("/contacts/new", {"email": "a@marke.de"})
        self.assertIn("gibt es schon", unescape(r.headers["location"].replace("%20", " ")))

    def test_csrf_and_origin_are_checked(self):
        r = self.client.post("/contacts/new", data={"name": "x"}, follow_redirects=False)
        self.assertEqual(r.status_code, 403)
        r = self.post("/contacts/new", {"name": "x"}, headers={"origin": "https://evil.example"})
        self.assertEqual(r.status_code, 403)

    def test_origin_of_current_host_is_accepted(self):
        # BASE_URL sagt localhost, aufgerufen wird über eine andere Adresse (z. B. 127.0.0.1)
        settings.base_url = "http://localhost:8090"
        self.addCleanup(setattr, settings, "base_url", "")
        r = self.post("/contacts/new", {"name": "x"}, headers={"origin": "http://testserver"})
        self.assertEqual(r.status_code, 303)
        r = self.post("/contacts/new", {"name": "y"}, headers={"origin": "http://localhost:8090"})
        self.assertEqual(r.status_code, 303)
        r = self.post("/contacts/new", {"name": "z"}, headers={"origin": "http://evil.example"})
        self.assertEqual(r.status_code, 403)

    def test_basic_auth(self):
        settings.basic_auth_user, settings.basic_auth_password = "ich", "pw"
        self.addCleanup(setattr, settings, "basic_auth_user", "")
        self.assertEqual(self.client.get("/").status_code, 401)
        self.assertEqual(self.client.get("/", auth=("ich", "pw")).status_code, 200)
        self.assertEqual(self.client.get("/healthz").status_code, 200)

    def test_edit_company_protects_manual_fields(self):
        self.post("/contacts/new", {"email": "max@marke-xy.de"})
        company = db.get_company(db.get_contact_by_email("max@marke-xy.de")["company_id"])
        self.assertIn("website", company["ai_fields"])
        data = {k: company[k] for k in ("name", "legal_name", "website", "description", "street", "zip", "city",
                                        "country", "vat_id", "register", "managing_directors", "phone", "email",
                                        "impressum_url", "notes")}
        data.update(street="Hauptstr. 1", website="javascript:alert(1)")
        self.post(f"/companies/{company['id']}", data)
        company = db.get_company(company["id"])
        self.assertEqual(company["street"], "Hauptstr. 1")
        self.assertEqual(company["website"], "")
        self.assertNotIn("website", company["ai_fields"])
        page = self.client.get(f"/companies/{company['id']}")
        self.assertIn("Hauptstr. 1", page.text)
        self.assertNotIn("javascript:", page.text)

    def test_change_company_of_contact_by_name(self):
        self.post("/contacts/new", {"name": "Max", "email": "max@agentur.de"})
        contact = db.get_contact_by_email("max@agentur.de")
        self.post(f"/contacts/{contact['id']}", {"name": "Max", "email": "max@agentur.de", "company": "Marke XY"})
        contact = db.get_contact(contact["id"])
        company = db.get_company(contact["company_id"])
        self.assertEqual(company["name"], "Marke XY")
        self.assertIsNone(company["domain"])  # agentur.de gehört schon der Agentur

    def test_upload_forwarded_eml(self):
        r = self.client.post("/import/eml", data={"csrf_token": self.csrf},
                             files={"files": ("mail.eml", forwarded_mail(), "message/rfc822")},
                             follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        contact = db.get_contact_by_email("max@marke-xy.de")
        self.assertEqual(contact["name"], "Max Mustermann")
        self.assertEqual(contact["tags"], "Kooperation")
        activities = db.list_activities(contact["id"])
        self.assertEqual(activities[0]["subject"], "Kooperationsanfrage")
        self.assertEqual(activities[0]["occurred_at"], "2025-11-03 09:00:00")
        self.assertIn("Kampagne im Dezember", activities[0]["summary"])
        page = self.client.get(f"/contacts/{contact['id']}").text
        self.assertIn("Kooperationsanfrage", page)
        # Dieselbe Mail nochmal: kein zweiter Verlaufseintrag
        self.client.post("/import/eml", data={"csrf_token": self.csrf},
                         files={"files": ("mail.eml", forwarded_mail(), "message/rfc822")})
        self.assertEqual(len(db.list_activities(contact["id"])), 1)

    def test_paste_text(self):
        r = self.post("/import/text", {"text": "Von: Erika <erika@agentur.de>\nBetreff: Event\n\nHallo!"})
        self.assertEqual(r.status_code, 303)
        self.assertIsNotNone(db.get_contact_by_email("erika@agentur.de"))

    def test_webhook(self):
        url = "/api/inbound"
        self.assertEqual(self.client.post(url, content=forwarded_mail()).status_code, 401)
        bad = self.client.post(url, content=forwarded_mail(), headers={"authorization": "Bearer falsch"})
        self.assertEqual(bad.status_code, 401)
        auth = {"authorization": "Bearer geheim"}
        r = self.client.post(url, content=forwarded_mail("fremd@spam.example", "<s@x>"), headers=auth)
        self.assertEqual(r.json()["status"], "rejected")
        r = self.client.post(url, content=forwarded_mail(), headers=auth)
        self.assertEqual(r.json()["status"], "ok")
        self.assertEqual(self.client.post(url, content=forwarded_mail(), headers=auth).json()["status"], "duplicate")
        status = self.client.get("/status").text
        self.assertIn("fremd@spam.example", status)
        self.assertIn("steht nicht in ALLOWED_SENDERS", status)

    def test_webhook_off_without_token(self):
        settings.inbound_token = ""
        self.assertEqual(self.client.post("/api/inbound", content=b"x").status_code, 404)

    def test_no_allowed_senders_rejects_everything(self):
        settings.allowed_senders = []
        result = ingest.process_raw(forwarded_mail(), "imap")
        self.assertEqual(result.status, "rejected")

    def test_ai_extraction_is_validated(self):
        settings.openrouter_api_key = "test"
        answer = {
            "contact_name": "Max Mustermann", "contact_email": "erfunden@nirgends.de",
            "contact_phone": "089 1234567", "contact_position": "Head of Influencer",
            "company_name": "Marke XY", "company_website": "https://marke-xy.de",
            "summary": "Marke XY plant eine Kampagne im Dezember.", "tags": ["Kampagne"],
        }
        with patch.object(llm, "chat_json", return_value=answer) as chat:
            result = ingest.process_raw(forwarded_mail(), "imap")
        self.assertEqual(result.status, "ok")
        self.assertIn("creator@gmail.com", chat.call_args.args[1])
        contact = db.get_contact(result.contact_id)
        self.assertEqual(contact["email"], "max@marke-xy.de")  # erfundene Adresse ignoriert
        self.assertEqual(contact["phone"], "089 1234567")
        self.assertEqual(contact["position"], "Head of Influencer")
        self.assertEqual(contact["tags"], "Kampagne, Kooperation")
        company = db.get_company(contact["company_id"])
        self.assertEqual(company["name"], "Marke XY")
        summary = db.list_activities(contact["id"])[0]["summary"]
        self.assertTrue(summary.startswith("Marke XY plant"))
        self.assertIn("Deine Notiz: #Kooperation", summary)

    def test_signature_address_becomes_billing_address(self):
        settings.openrouter_api_key = "test"
        msg = EmailMessage()
        msg["From"] = "Mia Mustermann | Musterklang Audio <creator@gmail.com>"
        msg["To"] = "crm@creator.de"
        msg["Subject"] = "Kooperation"
        msg["Message-ID"] = "<sig@test>"
        msg.set_content("Hallo!\n\nMia Mustermann\nMusterklang Audio GmbH\nMusterstraße 12 · 12345 Musterstadt\n"
                        "mia@musterklang-audio.de\n")
        answer = {"contact_name": "Mia Mustermann", "contact_email": "mia@musterklang-audio.de",
                  "company_name": "Musterklang Audio GmbH", "company_website": "musterklang-audio.de",
                  "company_street": "Musterstraße 12", "company_zip": "12345", "company_city": "Musterstadt",
                  "company_country": "Deutschland", "summary": "Anfrage.", "tags": []}
        with patch.object(llm, "chat_json", return_value=answer):
            result = ingest.process_raw(msg.as_bytes(), "imap")
        contact = db.get_contact(result.contact_id)
        self.assertEqual((contact["name"], contact["email"]), ("Mia Mustermann", "mia@musterklang-audio.de"))
        company = db.get_company(contact["company_id"])
        self.assertEqual((company["street"], company["zip"], company["city"]), ("Musterstraße 12", "12345", "Musterstadt"))
        self.assertEqual(company["country"], "")  # stand nicht in der Mail
        self.assertTrue({"street", "zip", "city"} <= set(company["ai_fields"].split(",")))
        # Straßen, die mit kurzen Wörtern beginnen
        text = "lina\nam teststadion 1 · 56789 probefeld"
        self.assertEqual(ingest.signature_address(
            {"company_street": "Am Teststadion 1", "company_zip": "56789", "company_city": "Probefeld"},
            text, "156789"), {"street": "Am Teststadion 1", "zip": "56789", "city": "Probefeld"})
        # Erfundene Adresse, die nicht im Text steht, wird verworfen
        self.assertEqual(ingest.signature_address({"company_street": "Hauptstr. 1", "company_zip": "99999"},
                                                  "text ohne adresse", "123"), {})

    def test_reimport_after_contact_was_deleted(self):
        ingest.process_raw(forwarded_mail(), "imap")
        contact = db.get_contact_by_email("max@marke-xy.de")
        self.assertEqual(ingest.process_raw(forwarded_mail(), "imap").status, "duplicate")
        db.delete_contact(contact["id"])
        result = ingest.process_raw(forwarded_mail(), "imap")
        self.assertEqual(result.status, "ok")
        self.assertEqual(len(db.list_activities(result.contact_id)), 1)

    def test_ai_failure_still_stores_contact(self):
        settings.openrouter_api_key = "test"
        with patch.object(llm, "chat_json", side_effect=llm.LLMError("OpenRouter: Guthaben aufgebraucht")):
            result = ingest.process_raw(forwarded_mail(), "imap")
        self.assertEqual(result.status, "ok")
        self.assertIn("Guthaben", result.detail)

    def test_export_csv(self):
        self.post("/contacts/new", {"name": "=HYPERLINK(\"x\")", "email": "max@marke-xy.de"})
        r = self.client.get("/export.csv")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.text.startswith("﻿Name;E-Mail"))
        self.assertIn("'=HYPERLINK", r.text)

    def test_pages_render(self):
        self.post("/contacts/new", {"name": "Max", "email": "max@marke-xy.de"})
        contact = db.get_contact_by_email("max@marke-xy.de")
        self.post(f"/contacts/{contact['id']}/notes", {"body": "Angebot geschickt"})
        for url in ("/", "/?q=max", "/?tag=x", "/companies", "/companies?q=marke", "/import", "/status",
                    "/contacts/new", f"/contacts/{contact['id']}", f"/companies/{contact['company_id']}"):
            with self.subTest(url=url):
                r = self.client.get(url)
                self.assertEqual(r.status_code, 200)
                self.assertIn("default-src 'self'", r.headers["content-security-policy"])
        self.assertIn("Angebot geschickt", self.client.get(f"/contacts/{contact['id']}").text)
        self.assertEqual(self.client.get("/contacts/999").status_code, 404)

    def test_delete_contact_and_activity(self):
        self.post("/contacts/new", {"name": "Max", "email": "max@marke-xy.de"})
        contact = db.get_contact_by_email("max@marke-xy.de")
        self.post(f"/contacts/{contact['id']}/notes", {"body": "Notiz"})
        activity = db.list_activities(contact["id"])[0]
        self.post(f"/activities/{activity['id']}/delete")
        self.assertEqual(db.list_activities(contact["id"]), [])
        self.post(f"/contacts/{contact['id']}/delete")
        self.assertIsNone(db.get_contact(contact["id"]))

    def test_enrich_button_requeues(self):
        self.post("/contacts/new", {"email": "max@marke-xy.de"})
        company_id = db.get_contact_by_email("max@marke-xy.de")["company_id"]
        db.finish_enrichment(company_id, "done", "fertig")
        r = self.post(f"/companies/{company_id}/enrich", {"next": "//evil.example"})
        self.assertEqual(r.headers["location"].split("?")[0], f"/companies/{company_id}")
        self.assertEqual(db.get_company(company_id)["enrich_status"], "pending")


if __name__ == "__main__":
    unittest.main()
