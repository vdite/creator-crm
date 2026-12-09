"""Hintergrund-Thread: Postfach abrufen und Firmen recherchieren."""
import logging
import threading
import time

from . import db, enrich, imap, ingest
from .config import settings

log = logging.getLogger("crm.worker")


def poll_mailbox() -> int:
    try:
        count = imap.poll(lambda raw: ingest.process_raw(raw, "imap"))
        db.set_state("imap_last_error", "")
        if count:
            log.info("%s Mail(s) aus dem Postfach übernommen", count)
        return count
    except Exception as exc:  # noqa: BLE001
        log.warning("Postfach-Abruf fehlgeschlagen: %s", exc)
        db.set_state("imap_last_error", f"{exc.__class__.__name__}: {exc}"[:500])
        return 0
    finally:
        db.set_state("imap_last_poll", db.now_utc())


class Worker:
    def __init__(self) -> None:
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._poll_now = threading.Event()
        self._thread: threading.Thread | None = None
        # -inf: gleich beim Start abrufen – time.monotonic() zählt ab Systemstart und ist
        # kurz nach einem Neustart kleiner als das Abrufintervall
        self._last_poll = float("-inf")

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="crm-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=5)

    def wake(self) -> None:
        self._wake.set()

    def poll_now(self) -> None:
        self._poll_now.set()
        self._wake.set()

    def _poll_due(self) -> bool:
        return time.monotonic() - self._last_poll >= settings.imap_poll_seconds

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            try:
                if settings.imap_enabled and (self._poll_due() or self._poll_now.is_set()):
                    self._poll_now.clear()
                    self._last_poll = time.monotonic()
                    poll_mailbox()
                while not self._stop.is_set():
                    company_id = db.claim_enrichment()
                    if company_id is None:
                        break
                    enrich.run(company_id)
            except Exception:  # noqa: BLE001 – der Thread muss weiterlaufen
                log.exception("Fehler im Hintergrund-Thread")
            self._wake.wait(timeout=15)


worker = Worker()
