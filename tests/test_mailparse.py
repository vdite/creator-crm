import unittest
from datetime import datetime
from email.message import EmailMessage
from zoneinfo import ZoneInfo

from app import mailparse

TZ = ZoneInfo("Europe/Berlin")
OWN = {"creator@gmail.com", "crm@creator.de"}


def is_own(address: str) -> bool:
    return address.lower() in OWN


def build(frm, to, subject, body, html=None, attach=None, msgid="<1@test>"):
    msg = EmailMessage()
    msg["From"] = frm
    msg["To"] = to
    msg["Subject"] = subject
    msg["Message-ID"] = msgid
    msg["Date"] = "Tue, 25 Nov 2025 10:00:00 +0100"
    msg.set_content(body)
    if html:
        msg.add_alternative(html, subtype="html")
    if attach is not None:
        msg.add_attachment(attach)
    return msg.as_bytes()


def parse(raw, trusted=False):
    return mailparse.parse_bytes(raw, is_own, TZ, trusted=trusted)


SIGNATURE = """Hallo,
wir würden gern mit dir eine Sommerkampagne umsetzen. Budget 2.500 €.

Viele Grüße
Max Mustermann
Influencer Marketing Manager
Marke XY GmbH
Tel. +49 89 1234567
www.marke-xy.de
"""


class ForwardTests(unittest.TestCase):
    def test_gmail_german_inline_forward(self):
        body = (
            "Bitte anlegen #Kooperation\n\n"
            "---------- Forwarded message ---------\n"
            "Von: Max Mustermann <max@marke-xy.de>\n"
            "Date: Mo., 3. Nov. 2025 um 10:15 Uhr\n"
            "Subject: Kooperationsanfrage Sommer\n"
            "To: <creator@gmail.com>\n\n\n" + SIGNATURE
        )
        pm = parse(build("Creator <creator@gmail.com>", "crm@creator.de", "Fwd: Kooperationsanfrage Sommer", body))
        self.assertEqual(pm.mode, "forward")
        self.assertEqual(pm.contact.email, "max@marke-xy.de")
        self.assertEqual(pm.contact.name, "Max Mustermann")
        self.assertEqual(pm.orig_subject, "Kooperationsanfrage Sommer")
        self.assertEqual(pm.orig_date, datetime(2025, 11, 3, 10, 15, tzinfo=TZ))
        self.assertEqual(pm.note, "Bitte anlegen #Kooperation")
        self.assertIn("Sommerkampagne", pm.content)

    def test_apple_mail_forward(self):
        body = (
            "Anfang der weitergeleiteten Nachricht:\n\n"
            "Von: Erika Beispiel <erika@agentur.de>\n"
            "Betreff: Event in Hamburg\n"
            "Datum: 3. November 2025 um 09:30:00 MEZ\n"
            "An: creator@gmail.com\n\n"
            "Hi, wir laden dich ein …"
        )
        pm = parse(build("creator@gmail.com", "crm@creator.de", "WG: Event in Hamburg", body))
        self.assertEqual(pm.contact.email, "erika@agentur.de")
        self.assertEqual(pm.orig_subject, "Event in Hamburg")
        self.assertEqual(pm.orig_date, datetime(2025, 11, 3, 9, 30, tzinfo=TZ))
        self.assertEqual(pm.note, "")

    def test_outlook_forward_with_mailto_and_reversed_name(self):
        body = (
            "FYI\n\n________________________________\n"
            "Von: Mustermann, Max [mailto:max@marke-xy.de]\n"
            "Gesendet: Montag, 3. November 2025 10:00\n"
            "An: Creator <creator@gmail.com>\n"
            "Betreff: Anfrage\n\n" + SIGNATURE
        )
        pm = parse(build("creator@gmail.com", "crm@creator.de", "WG: Anfrage", body))
        self.assertEqual(pm.contact.email, "max@marke-xy.de")
        self.assertEqual(pm.contact.name, "Max Mustermann")
        self.assertEqual(pm.note, "FYI")

    def test_thunderbird_order_subject_first(self):
        body = (
            "-------- Weitergeleitete Nachricht --------\n"
            "Betreff: Testprodukt\n"
            "Datum: Mon, 3 Nov 2025 10:00:00 +0100\n"
            "Von: PR Team <presse@marke.de>\n"
            "An: creator@gmail.com\n\nHallo!"
        )
        pm = parse(build("creator@gmail.com", "crm@creator.de", "Fwd: Testprodukt", body))
        self.assertEqual(pm.contact.email, "presse@marke.de")
        self.assertEqual(pm.orig_subject, "Testprodukt")

    def test_html_only_forward(self):
        html = (
            "<div>Siehe unten</div><div><br></div>"
            "<div>---------- Forwarded message ---------</div>"
            "<p><b>Von:</b> Max Mustermann &lt;max@marke-xy.de&gt;</p>"
            "<p><b>Gesendet:</b> Montag, 3. November 2025 10:00</p>"
            "<p><b>Betreff:</b> Anfrage</p><p>Hallo zusammen</p>"
        )
        msg = EmailMessage()
        msg["From"] = "creator@gmail.com"
        msg["To"] = "crm@creator.de"
        msg["Subject"] = "Fwd: Anfrage"
        msg.set_content(html, subtype="html")
        pm = parse(msg.as_bytes())
        self.assertEqual(pm.contact.email, "max@marke-xy.de")
        self.assertEqual(pm.note, "Siehe unten")

    def test_forward_as_attachment(self):
        inner = EmailMessage()
        inner["From"] = "Max Mustermann <max@marke-xy.de>"
        inner["To"] = "creator@gmail.com"
        inner["Subject"] = "Kooperation"
        inner["Message-ID"] = "<orig@marke-xy.de>"
        inner["Date"] = "Mon, 3 Nov 2025 10:00:00 +0100"
        inner.set_content(SIGNATURE)
        pm = parse(build("creator@gmail.com", "crm@creator.de", "Fwd: Kooperation", "#wichtig", attach=inner))
        self.assertEqual(pm.mode, "attached")
        self.assertEqual(pm.contact.email, "max@marke-xy.de")
        self.assertEqual(pm.orig_message_id, "<orig@marke-xy.de>")
        self.assertEqual(pm.note, "#wichtig")
        self.assertIn("Sommerkampagne", pm.content)

    def test_bcc_reply_uses_recipient(self):
        body = (
            "Hi Max, anbei mein Angebot.\n\n"
            "Am Mo., 3. Nov. 2025 um 10:15 Uhr schrieb Max Mustermann <max@marke-xy.de>:\n"
            "> Hallo, wir würden gern …"
        )
        pm = parse(build("creator@gmail.com", "Max Mustermann <max@marke-xy.de>", "AW: Anfrage", body))
        self.assertEqual(pm.mode, "bcc")
        self.assertEqual(pm.contact.email, "max@marke-xy.de")

    def test_forwarded_own_reply_finds_partner(self):
        body = (
            "---------- Forwarded message ---------\n"
            "From: Creator <creator@gmail.com>\n"
            "Date: Mon, Nov 3, 2025 at 11:00 AM\n"
            "Subject: Re: Anfrage\n"
            "To: Max Mustermann <max@marke-xy.de>\n\n"
            "Danke für die Anfrage!\n\n"
            "On Mon, Nov 3, 2025 at 10:15 AM Max Mustermann <max@marke-xy.de> wrote:\n> Hallo"
        )
        pm = parse(build("creator@gmail.com", "crm@creator.de", "Fwd: Re: Anfrage", body))
        self.assertEqual(pm.contact.email, "max@marke-xy.de")
        self.assertEqual(pm.contact.name, "Max Mustermann")
        self.assertEqual(pm.orig_subject, "Anfrage")

    def test_uploaded_original_mail_is_direct(self):
        pm = parse(build("Max Mustermann <max@marke-xy.de>", "creator@gmail.com", "Kooperation", SIGNATURE),
                   trusted=True)
        self.assertEqual(pm.mode, "direct")
        self.assertEqual(pm.contact.email, "max@marke-xy.de")

    def test_role_address_is_ranked_last(self):
        body = (
            "---------- Forwarded message ---------\n"
            "From: Marke XY <noreply@marke-xy.de>\n"
            "Reply-To: Max Mustermann <max@marke-xy.de>\n"
            "Date: Mon, 3 Nov 2025 10:00:00 +0100\n"
            "Subject: Anfrage\n\nHallo"
        )
        pm = parse(build("creator@gmail.com", "crm@creator.de", "Fwd: Anfrage", body))
        self.assertEqual(pm.contact.email, "max@marke-xy.de")

    def test_pasted_text(self):
        pm = mailparse.parse_text(
            "Von: Max Mustermann <max@marke-xy.de>\nBetreff: Hallo\nDatum: 03.11.2025 10:00\n\nText", is_own, TZ
        )
        self.assertEqual(pm.contact.email, "max@marke-xy.de")
        self.assertEqual(pm.orig_date, datetime(2025, 11, 3, 10, 0, tzinfo=TZ))


class HelperTests(unittest.TestCase):
    def test_dates(self):
        cases = {
            "Mon, 3 Nov 2025 10:00:00 +0100": datetime(2025, 11, 3, 9, 0, tzinfo=ZoneInfo("UTC")),
            "Mon, Nov 3, 2025 at 2:05 PM": datetime(2025, 11, 3, 14, 5, tzinfo=TZ),
            "Montag, 3. November 2025 10:00": datetime(2025, 11, 3, 10, 0, tzinfo=TZ),
            "03.11.25, 08:01": datetime(2025, 11, 3, 8, 1, tzinfo=TZ),
            "2025-11-03 07:00": datetime(2025, 11, 3, 7, 0, tzinfo=TZ),
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(mailparse.parse_loose_date(value, TZ), expected)
        self.assertIsNone(mailparse.parse_loose_date("irgendwann", TZ))

    def test_people(self):
        people = mailparse.parse_people('"Beispiel, Erika" <erika@a.de>, Max <max@b.de>; c@c.de')
        self.assertEqual([(p.name, p.email) for p in people],
                         [("Erika Beispiel", "erika@a.de"), ("Max", "max@b.de"), ("", "c@c.de")])

    def test_display_name_without_company_suffix(self):
        cases = {
            '"Mia Mustermann | Musterklang Audio" <mia@a.de>': "Mia Mustermann",
            "Max Mustermann – Marke XY <max@a.de>": "Max Mustermann",
            "Erika Beispiel (Agentur Z) <erika@a.de>": "Erika Beispiel",
            "Anna Müller-Lüdenscheidt <anna@a.de>": "Anna Müller-Lüdenscheidt",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(mailparse.parse_people(value)[0].name, expected)

    def test_name_from_address(self):
        self.assertEqual(mailparse.name_from_address("max.mustermann@x.de"), "Max Mustermann")
        self.assertEqual(mailparse.name_from_address("info@x.de"), "")
        self.assertEqual(mailparse.name_from_address("mm1983@x.de"), "")

    def test_clean_subject(self):
        self.assertEqual(mailparse.clean_subject("WG: AW: Fwd: Re: Hallo"), "Hallo")


if __name__ == "__main__":
    unittest.main()
