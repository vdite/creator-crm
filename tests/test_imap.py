import re
import tempfile
import unittest
from unittest.mock import patch

from app import db, imap
from app.config import settings


class FakeIMAP:
    """Minimaler IMAP-Server im Speicher: uid -> Empfängeradresse."""

    def __init__(self, messages: dict[int, str], caps: bytes = b"IMAP4rev1 MOVE UIDPLUS",
                 folders=("INBOX",), prefix: str = "", creatable=None, move_ok: bool = True):
        self.messages = messages
        self.caps = caps
        self.calls: list[tuple] = []
        self.folders = set(folders)
        self.prefix = prefix
        self.creatable = creatable  # None = jeder Name erlaubt, sonst Menge erlaubter Namen
        self.move_ok = move_ok

    def login(self, *_):
        return "OK", [b""]

    def select(self, _):
        return "OK", [str(len(self.messages)).encode()]

    def response(self, code):
        return code, [b"4711"]

    def create(self, quoted):
        name = quoted.strip('"')
        self.calls.append(("CREATE", name))
        if self.creatable is None or name in self.creatable:
            self.folders.add(name)
            return "OK", [b"CREATE completed"]
        return "NO", [b"[CANNOT] Invalid mailbox name"]

    def subscribe(self, quoted):
        self.calls.append(("SUBSCRIBE", quoted.strip('"')))
        return "OK", [b""]

    def list(self):
        return "OK", [f'(\\HasNoChildren) "." "{f}"'.encode() for f in sorted(self.folders)]

    def namespace(self):
        return "OK", [f'(("{self.prefix}" ".")) NIL NIL'.encode()]

    def capability(self):
        return "OK", [self.caps]

    def expunge(self):
        self.calls.append(("EXPUNGE-ALL",))
        return "OK", [b""]

    def logout(self):
        return "BYE", [b""]

    def uid(self, command, *args):
        self.calls.append((command, *args))
        if command == "SEARCH":
            criteria = args[1]
            uids = sorted(self.messages)
            m = re.search(r'TO "([^"]+)"', criteria)
            if m:
                uids = [u for u in uids if self.messages[u] == m.group(1)]
            r = re.match(r"UID (\d+):\*", criteria)
            if r:
                # IMAP-Eigenheit: n:* enthält immer die höchste UID
                uids = sorted({u for u in uids if u >= int(r.group(1))} | ({max(uids)} if uids else set()))
            return "OK", [" ".join(map(str, uids)).encode()]
        if command == "FETCH":
            return "OK", [(b"1 (BODY[] {3}", f"mail {int(args[0])}".encode()), b")"]
        if command in ("MOVE", "COPY") and not self.move_ok:
            return "NO", [b"[TRYCREATE] Mailbox doesn't exist"]
        return "OK", [b""]

    def touched(self, command):
        return [int(c[1]) for c in self.calls if c[0] == command and c[1][:1].isdigit()]


class ImapTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        settings.data_dir = self.tempdir.name
        settings.db_path = f"{self.tempdir.name}/crm.db"
        settings.imap_folder = "INBOX"
        settings.imap_move_to = ""
        settings.imap_recipient = ""
        self.addCleanup(setattr, settings, "imap_recipient", "")
        self.addCleanup(setattr, settings, "imap_move_to", "")
        db.init_db()

    def poll(self, fake):
        seen = []
        with patch.object(imap, "_connect", return_value=fake):
            count = imap.poll(lambda raw: seen.append(raw))
        return count, seen

    def test_shared_mailbox_only_touches_crm_mails(self):
        settings.imap_recipient = "crm@example.com"
        fake = FakeIMAP({1: "crm@example.com", 2: "info@example.com", 3: "crm@example.com"})
        count, seen = self.poll(fake)
        self.assertEqual(count, 2)
        self.assertEqual(seen, [b"mail 1", b"mail 3"])
        self.assertEqual(fake.touched("STORE"), [1, 3])  # Mail 2 bleibt ungelesen
        search = next(c for c in fake.calls if c[0] == "SEARCH")[2]
        self.assertIn('TO "crm@example.com"', search)
        self.assertIn("SINCE", search)  # erster Lauf nur die letzten Tage
        # Zweiter Lauf: nichts Neues, auch nicht durch die "n:*"-Eigenheit
        count, seen = self.poll(FakeIMAP(fake.messages))
        self.assertEqual((count, seen), (0, []))
        # Neue Mail kommt dazu
        fake.messages[4] = "crm@example.com"
        count, seen = self.poll(FakeIMAP(fake.messages))
        self.assertEqual(seen, [b"mail 4"])

    def test_shared_mailbox_never_expunges_everything(self):
        settings.imap_recipient = "crm@example.com"
        settings.imap_move_to = "CRM"
        fake = FakeIMAP({1: "crm@example.com", 2: "info@example.com"}, caps=b"IMAP4rev1")
        self.poll(fake)
        self.assertEqual(fake.touched("COPY"), [1])
        self.assertNotIn(("EXPUNGE-ALL",), fake.calls)

    def test_shared_mailbox_uses_uid_expunge_when_available(self):
        settings.imap_recipient = "crm@example.com"
        settings.imap_move_to = "CRM"
        fake = FakeIMAP({1: "crm@example.com"}, caps=b"IMAP4rev1 UIDPLUS")
        self.poll(fake)
        self.assertIn(("EXPUNGE", b"1"), fake.calls)
        self.assertNotIn(("EXPUNGE-ALL",), fake.calls)

    def test_dedicated_mailbox_moves_with_move_command(self):
        settings.imap_move_to = "CRM"
        fake = FakeIMAP({1: "a@x.de", 2: "b@x.de"})
        count, _ = self.poll(fake)
        self.assertEqual(count, 2)
        self.assertEqual(next(c for c in fake.calls if c[0] == "SEARCH")[2], "ALL")
        self.assertEqual(fake.touched("MOVE"), [1, 2])

    def test_normal_inbox_without_recipient_is_not_touched(self):
        # Sicherung: ohne IMAP_RECIPIENT und mit vielen Mails nichts anfassen
        settings.imap_move_to = "CRM"
        fake = FakeIMAP({i: "info@example.com" for i in range(1, 120)})
        with self.assertRaises(RuntimeError) as ctx:
            self.poll(fake)
        self.assertIn("IMAP_RECIPIENT", str(ctx.exception))
        self.assertEqual([c for c in fake.calls if c[0] in ("FETCH", "STORE", "MOVE", "COPY")], [])

    def test_worker_reports_safety_stop_on_status_page(self):
        from app import worker
        settings.imap_move_to = "CRM"
        fake = FakeIMAP({i: "info@example.com" for i in range(1, 120)})
        with patch.object(imap, "_connect", return_value=fake):
            worker.poll_mailbox()
        self.assertIn("nichts verändert", db.get_state("imap_last_error"))

    def test_server_with_inbox_prefix_gets_inbox_dot_crm(self):
        # z. B. Courier-IMAP: Ordner müssen unter "INBOX." liegen
        settings.imap_recipient = "crm@example.com"
        settings.imap_move_to = "CRM"
        fake = FakeIMAP({1: "crm@example.com"}, prefix="INBOX.", creatable={"INBOX.CRM"})
        self.poll(fake)
        self.assertIn(("SUBSCRIBE", "INBOX.CRM"), fake.calls)
        move = next(c for c in fake.calls if c[0] == "MOVE")
        self.assertEqual(move[2], '"INBOX.CRM"')

    def test_existing_folder_is_reused(self):
        settings.imap_recipient = "crm@example.com"
        settings.imap_move_to = "CRM"
        fake = FakeIMAP({1: "crm@example.com"}, folders=("INBOX", "INBOX.CRM"), creatable=set())
        self.poll(fake)
        self.assertNotIn("CREATE", [c[0] for c in fake.calls])
        self.assertEqual(next(c for c in fake.calls if c[0] == "MOVE")[2], '"INBOX.CRM"')

    def test_no_mail_is_touched_if_folder_cannot_be_created(self):
        settings.imap_recipient = "crm@example.com"
        settings.imap_move_to = "CRM"
        fake = FakeIMAP({1: "crm@example.com"}, creatable=set())
        with self.assertRaises(RuntimeError) as ctx:
            self.poll(fake)
        self.assertIn("nichts verändert", str(ctx.exception))
        self.assertEqual([c for c in fake.calls if c[0] in ("SEARCH", "FETCH", "STORE", "MOVE")], [])

    def test_failed_move_stops_polling(self):
        settings.imap_recipient = "crm@example.com"
        settings.imap_move_to = "CRM"
        fake = FakeIMAP({1: "crm@example.com", 2: "crm@example.com"}, move_ok=False)
        with self.assertRaises(RuntimeError):
            self.poll(fake)
        self.assertEqual(fake.touched("FETCH"), [1])  # Mail 2 bleibt unangetastet
        # Mail 1 wurde aber übernommen und wird nicht doppelt verarbeitet
        self.assertEqual(self.poll(FakeIMAP({1: "crm@example.com"}))[0], 0)

    def test_recipient_counts_as_own_address(self):
        settings.imap_recipient = "crm@example.com"
        self.assertTrue(settings.is_own("CRM@example.com"))
        self.assertEqual(settings.crm_address, "crm@example.com")

    def test_worker_polls_right_after_start_even_after_reboot(self):
        # time.monotonic() zählt ab Systemstart – kurz nach einem Neustart ist er kleiner als das Intervall
        from app import worker
        with patch.object(worker.time, "monotonic", return_value=5.0):
            self.assertTrue(worker.Worker()._poll_due())



if __name__ == "__main__":
    unittest.main()
