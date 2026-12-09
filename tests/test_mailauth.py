import tempfile
import unittest
from email.message import EmailMessage

from app import db, ingest, mailauth
from app.config import settings

# Beispieldaten (example.com / TEST-NET-Adressen), Aufbau wie bei echten Providern
PROVIDER = "mailprovider.example"
PASS = (
    "mx1.mailprovider.example; dkim=pass header.d=example.com header.s=s1 header.b=AbCdEfGh; "
    "dmarc=pass (policy=none) header.from=example.com; spf=pass (mx1.mailprovider.example: domain of "
    '"bounce@em1.example.com" designates 192.0.2.10 as permitted sender) '
    'smtp.mailfrom="bounce@em1.example.com"'
)
SPOOF = (
    "mx2.mailprovider.example; dkim=none; dmarc=fail (policy=none) header.from=example.com; "
    "spf=softfail (mx2.mailprovider.example: domain of evil@spam.example does not designate "
    "203.0.113.5 as permitted sender) smtp.mailfrom=evil@spam.example"
)


def forward(auth_results: list[str], sender="ich@example.com", msgid="<auth@test>"):
    msg = EmailMessage()
    for value in auth_results:
        msg["Authentication-Results"] = value
    msg["From"] = sender
    msg["To"] = "crm@example.com"
    msg["Subject"] = "Fwd: Anfrage"
    msg["Message-ID"] = msgid
    msg.set_content(
        "---------- Forwarded message ---------\nFrom: Max Mustermann <max@marke-xy.de>\n"
        "Date: Mon, 3 Nov 2025 10:00:00 +0100\nSubject: Anfrage\n\nHallo!"
    )
    return msg.as_bytes()


class VerdictTests(unittest.TestCase):
    def test_provider_pass(self):
        v = mailauth.evaluate([PASS], "ich@example.com", PROVIDER)
        self.assertTrue(v.verified)
        self.assertEqual(v.dmarc, "pass")

    def test_spoofed_sender_fails(self):
        v = mailauth.evaluate([SPOOF], "ich@example.com", PROVIDER)
        self.assertFalse(v.verified)
        self.assertIn("dmarc=fail", v.label())

    def test_only_topmost_header_counts(self):
        # Fälscher schreibt selbst einen "pass"-Vermerk hinein – der echte Server setzt seinen darüber
        v = mailauth.evaluate([SPOOF, PASS], "ich@example.com", PROVIDER)
        self.assertFalse(v.verified)

    def test_vermerk_from_other_server_is_not_trusted(self):
        fake = PASS.replace("mx1.mailprovider.example;", "mx.evil.example;", 1)
        self.assertFalse(mailauth.evaluate([fake], "ich@example.com", PROVIDER).verified)
        lookalike = PASS.replace("mailprovider.example;", "notmailprovider.example;", 1)
        self.assertFalse(mailauth.evaluate([lookalike], "ich@example.com", PROVIDER).verified)

    def test_pass_for_other_domain_does_not_count(self):
        # DMARC/DKIM bestanden – aber für eine andere Domain als den Absender
        v = mailauth.evaluate([PASS], "ich@example.org", PROVIDER)
        self.assertFalse(v.verified)

    def test_dkim_alone_is_enough_when_aligned(self):
        ar = "mx.mailprovider.example; dkim=pass header.d=mail.example.net header.s=s1; spf=pass smtp.mailfrom=x@example.net"
        self.assertTrue(mailauth.evaluate([ar], "ich@example.net", PROVIDER).verified)


class IngestAuthTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        settings.data_dir = self.tempdir.name
        settings.db_path = f"{self.tempdir.name}/crm.db"
        settings.openrouter_api_key = ""
        settings.allowed_senders = ["@example.com"]
        settings.mail_auth_server = PROVIDER
        self.addCleanup(setattr, settings, "mail_auth_server", "")
        db.init_db()

    def test_verified_forward_is_accepted(self):
        result = ingest.process_raw(forward([PASS]), "imap")
        self.assertEqual(result.status, "ok")
        self.assertIn("Absender bestätigt", result.detail)

    def test_spoofed_forward_is_rejected(self):
        result = ingest.process_raw(forward([SPOOF, PASS]), "imap")
        self.assertEqual(result.status, "rejected")
        self.assertIn("vermutlich gefälscht", result.detail)
        self.assertIsNone(db.get_contact_by_email("max@marke-xy.de"))

    def test_mail_without_vermerk_is_rejected(self):
        self.assertEqual(ingest.process_raw(forward([]), "imap").status, "rejected")

    def test_uploads_are_not_checked(self):
        # Hochladen im CRM ist durch den Login geschützt
        self.assertEqual(ingest.process_raw(forward([]), "upload", trusted=True).status, "ok")

    def test_without_setting_the_vermerk_is_only_shown(self):
        settings.mail_auth_server = ""
        result = ingest.process_raw(forward([SPOOF]), "imap")
        self.assertEqual(result.status, "ok")
        self.assertIn("dmarc=fail laut mx2.mailprovider.example", result.detail)


if __name__ == "__main__":
    unittest.main()
