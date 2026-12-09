import socket
import tempfile
import unittest
from unittest.mock import patch

from app import crm, db, enrich, llm
from app.config import settings

HOME = """<html><head><title>Marke XY – Mode</title><meta name="description" content="Faire Mode aus München"></head>
<body><nav><a href="/shop">Shop</a><a href="/kontakt">Kontakt</a><a href="/datenschutz">Datenschutz</a>
<a href="/rechtliches/impressum">Impressum</a></nav></body></html>"""
IMPRESSUM = """<html><body><h1>Impressum</h1><p>Angaben gemäß § 5 DDG</p>
<p>Marke XY GmbH<br>Musterstraße 12<br>80331 München</p>
<p>Geschäftsführer: Max Mustermann</p><p>Registergericht: Amtsgericht München, HRB 123456</p>
<p>USt-IdNr.: DE 123 456 789</p><p>Telefon: +49 89 1234567</p><p>E-Mail: info@marke-xy.de</p></body></html>"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        settings.data_dir = self.tempdir.name
        settings.db_path = f"{self.tempdir.name}/crm.db"
        settings.openrouter_api_key = ""
        settings.ai_web_search = True
        db.init_db()


class DomainTests(unittest.TestCase):
    def test_registered_domain(self):
        self.assertEqual(enrich.registered_domain("www.marke.de"), "marke.de")
        self.assertEqual(enrich.registered_domain("mail.marke.co.uk"), "marke.co.uk")
        self.assertEqual(enrich.registered_domain("news.shop.marke.de"), "marke.de")

    def test_freemail_has_no_company(self):
        self.assertEqual(enrich.company_domain_for_email("x@gmail.com"), "")
        self.assertEqual(enrich.company_domain_for_email("x@team.marke.de"), "marke.de")

    def test_normalize_website(self):
        self.assertEqual(enrich.normalize_website("Marke.de/about"), "https://marke.de")
        self.assertEqual(enrich.normalize_website("javascript:alert(1)"), "")
        self.assertFalse(enrich.usable_company_site("https://instagram.com/marke"))

    def test_impressum_link_ranking(self):
        links = enrich.link_candidates("https://marke-xy.de/", HOME)
        self.assertEqual(links[0][1], "https://marke-xy.de/rechtliches/impressum")
        self.assertIn("https://marke-xy.de/kontakt", [u for _, u in links])
        self.assertNotIn("https://marke-xy.de/shop", [u for _, u in links])


class FetchSafetyTests(unittest.TestCase):
    def test_private_addresses_are_blocked(self):
        for ip in ("127.0.0.1", "10.0.0.5", "192.168.1.20", "169.254.169.254", "::1"):
            fake = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))]
            with self.subTest(ip=ip), patch("socket.getaddrinfo", return_value=fake):
                with self.assertRaises(enrich.FetchError):
                    enrich.fetch("https://evil.example/")

    def test_only_standard_ports(self):
        with self.assertRaises(enrich.FetchError):
            enrich.fetch("http://example.com:8080/")
        with self.assertRaises(enrich.FetchError):
            enrich.fetch("file:///etc/passwd")


class SanitizeTests(unittest.TestCase):
    def test_values_must_appear_in_text(self):
        text = enrich.page_text(IMPRESSUM)
        data = {"vat_id": "DE 123 456 789", "zip": "80331", "phone": "+49 89 1234567",
                "email": "info@marke-xy.de", "street": "Musterstraße 12", "register": "null"}
        clean = enrich.sanitize(data, text)
        self.assertEqual(clean["vat_id"], "DE123456789")
        self.assertEqual(clean["zip"], "80331")
        self.assertNotIn("register", clean)
        invented = enrich.sanitize({"vat_id": "DE999999999", "zip": "10115", "phone": "030 9999999",
                                    "email": "x@y.de"}, text)
        self.assertEqual(invented, {})


class RunTests(Base):
    def _fake_fetch(self, url, max_bytes=0):
        pages = {
            "https://marke-xy.de": HOME,
            "https://marke-xy.de/rechtliches/impressum": IMPRESSUM,
        }
        if url.rstrip("/") in pages:
            return url, pages[url.rstrip("/")]
        raise enrich.FetchError("HTTP 404")

    def test_without_ai_only_links_are_stored(self):
        company_id = crm.find_or_create_company(email="max@marke-xy.de")
        with patch.object(enrich, "fetch", side_effect=self._fake_fetch):
            enrich.run(company_id)
        company = db.get_company(company_id)
        self.assertEqual(company["enrich_status"], "done")
        self.assertEqual(company["impressum_url"], "https://marke-xy.de/rechtliches/impressum")
        self.assertEqual(company["description"], "Faire Mode aus München")
        self.assertIn("KI nicht konfiguriert", company["enrich_note"])

    def test_ai_fills_billing_address_but_keeps_manual_values(self):
        settings.openrouter_api_key = "test"
        company_id = crm.find_or_create_company(email="max@marke-xy.de")
        crm.save_company_form(company_id, {"city": "Muenchen (Büro)"})
        answer = {"name": "Marke XY", "legal_name": "Marke XY GmbH", "street": "Musterstraße 12",
                  "zip": "80331", "city": "München", "country": "Deutschland", "vat_id": "DE123456789",
                  "register": "Amtsgericht München, HRB 123456", "managing_directors": "Max Mustermann",
                  "phone": "+49 89 1234567", "email": "info@marke-xy.de", "description": "Faire Mode."}
        with patch.object(enrich, "fetch", side_effect=self._fake_fetch), \
                patch.object(llm, "chat_json", return_value=answer) as chat:
            enrich.run(company_id)
        self.assertIn("Impressum", chat.call_args.args[1])
        company = db.get_company(company_id)
        self.assertEqual(company["legal_name"], "Marke XY GmbH")
        self.assertEqual(company["street"], "Musterstraße 12")
        self.assertEqual(company["vat_id"], "DE123456789")
        self.assertEqual(company["city"], "Muenchen (Büro)")  # Handeingabe bleibt
        self.assertIn("street", company["ai_fields"].split(","))
        self.assertNotIn("city", company["ai_fields"].split(","))
        self.assertEqual(company["enrich_status"], "done")
        self.assertIn("USt-IdNr.: DE123456789", crm.billing_block(company))

    def test_web_search_when_no_website_known(self):
        settings.openrouter_api_key = "test"
        company_id = crm.find_or_create_company(name="Marke XY")
        web = {"website": "marke-xy.de", "impressum_url": "", "street": "", "legal_name": ""}
        answer = {"legal_name": "Marke XY GmbH", "street": "Musterstraße 12", "zip": "80331"}
        with patch.object(enrich, "fetch", side_effect=self._fake_fetch), \
                patch.object(llm, "web_json", return_value=(web, ["https://marke-xy.de/"])) as search, \
                patch.object(llm, "chat_json", return_value=answer):
            enrich.run(company_id)
        search.assert_called_once()
        company = db.get_company(company_id)
        self.assertEqual(company["domain"], "marke-xy.de")
        self.assertEqual(company["legal_name"], "Marke XY GmbH")
        self.assertEqual(company["impressum_url"], "https://marke-xy.de/rechtliches/impressum")

    def test_transient_ai_error_is_retried(self):
        settings.openrouter_api_key = "test"
        company_id = crm.find_or_create_company(email="max@marke-xy.de")
        self.assertEqual(db.claim_enrichment(), company_id)
        with patch.object(enrich, "fetch", side_effect=self._fake_fetch), \
                patch.object(llm, "chat_json", side_effect=llm.LLMError("HTTP 503", transient=True)):
            enrich.run(company_id)
        company = db.get_company(company_id)
        self.assertEqual(company["enrich_status"], "pending")
        self.assertIsNotNone(company["enrich_next_at"])
        self.assertIsNone(db.claim_enrichment())  # erst später wieder dran

    def test_permanent_ai_error_fails(self):
        settings.openrouter_api_key = "test"
        company_id = crm.find_or_create_company(email="max@marke-xy.de")
        with patch.object(enrich, "fetch", side_effect=self._fake_fetch), \
                patch.object(llm, "chat_json", side_effect=llm.LLMError("OpenRouter: API-Key ungültig")):
            enrich.run(company_id)
        company = db.get_company(company_id)
        self.assertEqual(company["enrich_status"], "failed")
        self.assertIn("API-Key", company["enrich_note"])


class LLMTests(Base):
    def test_parse_json_tolerates_fences(self):
        self.assertEqual(llm.parse_json('```json\n{"a": 1}\n```'), {"a": 1})
        self.assertEqual(llm.parse_json('Hier: {"a": 2} – fertig'), {"a": 2})
        with self.assertRaises(llm.LLMError):
            llm.parse_json("kein json")


if __name__ == "__main__":
    unittest.main()
