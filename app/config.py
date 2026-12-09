"""Konfiguration aus Umgebungsvariablen."""
import os
from urllib.parse import urlparse

from . import i18n


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _bool(name: str, default: bool = False) -> bool:
    v = os.getenv(name)
    if v is None or not v.strip():
        return default
    return v.strip().lower() in ("1", "true", "yes", "on", "ja")


def _int(name: str, default: int) -> int:
    v = _env(name)
    return int(v) if v else default


def _choice(name: str, default: str, choices: set[str]) -> str:
    value = _env(name, default).lower()
    if value not in choices:
        raise ValueError(f"{name} must be one of / muss einer dieser Werte sein: {', '.join(sorted(choices))}")
    return value


def _list(name: str) -> list[str]:
    return [a.strip().lower() for a in _env(name).replace(";", ",").split(",") if a.strip()]


def _matches(address: str, patterns: list[str]) -> bool:
    """Adresse gegen Liste prüfen; Einträge wie "@firma.de" gelten für die ganze Domain."""
    address = address.strip().lower()
    if not address or "@" not in address:
        return False
    domain = address.rsplit("@", 1)[1]
    for p in patterns:
        if p.startswith("@"):
            if domain == p[1:]:
                return True
        elif address == p:
            return True
    return False


PLACEHOLDER_PASSWORD = "CHANGE-ME"
# Geheimnisse, die Vorlagen und Generatoren mit Platzhaltern vorbelegen
SECRET_VARS = ("BASIC_AUTH_PASSWORD", "OPENROUTER_API_KEY", "IMAP_PASSWORD", "INBOUND_TOKEN")


def _is_placeholder(value: str) -> bool:
    """CHANGE-ME oder ein Platzhalter in eckigen Klammern wie [HIER-PASSWORT-EINTRAGEN]."""
    value = (value or "").strip()
    return value.upper() == PLACEHOLDER_PASSWORD or (len(value) > 2 and value[0] == "[" and value[-1] == "]")

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class Settings:
    def __init__(self) -> None:
        self.data_dir = _env("DATA_DIR", "/data")
        self.db_path = os.path.join(self.data_dir, "crm.db")
        self.tz = _env("TZ", "Europe/Berlin")
        # de | en – leer: bestehende Installationen deutsch, neue englisch (siehe i18n.resolve)
        try:
            self.language = i18n.parse(_env("LANGUAGE"))
        except ValueError:
            raise ValueError("LANGUAGE must be de or en / LANGUAGE muss de oder en sein") from None

        # Web
        self.base_url = _env("BASE_URL").rstrip("/")
        if self.base_url:
            parsed = urlparse(self.base_url)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ValueError("BASE_URL must be a full http(s) URL / BASE_URL muss eine vollständige http(s)-URL sein")
        self.basic_auth_user = _env("BASIC_AUTH_USER")
        self.basic_auth_password = os.getenv("BASIC_AUTH_PASSWORD", "")
        if self.basic_auth_user and not self.basic_auth_password:
            raise ValueError("BASIC_AUTH_PASSWORD must not be empty when BASIC_AUTH_USER is set / "
                             "BASIC_AUTH_PASSWORD darf bei gesetztem BASIC_AUTH_USER nicht leer sein")
        # Platzhalter aus Vorlage oder Generator – sonst liefe die App mit einem bekannten Passwort
        for name in SECRET_VARS:
            if _is_placeholder(os.getenv(name, "")):
                raise ValueError(f"Replace the placeholder in {name} / Platzhalter in {name} ersetzen")

        # KI über OpenRouter
        self.openrouter_api_key = _env("OPENROUTER_API_KEY")
        self.openrouter_model = _env("OPENROUTER_MODEL", "anthropic/claude-haiku-5.5")
        self.openrouter_base_url = _env("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
        self.ai_web_search = _bool("AI_WEB_SEARCH", True)
        # deny = nur Anbieter, die Eingaben weder speichern noch zum Training nutzen
        self.ai_data_collection = _choice("AI_DATA_COLLECTION", "deny", {"deny", "allow"})
        # Leer = passend zur Sprache der Oberfläche
        self.ai_language_setting = _env("AI_LANGUAGE")

        # E-Mail-Import per IMAP
        self.imap_host = _env("IMAP_HOST")
        self.imap_port = _int("IMAP_PORT", 993)
        self.imap_security = _choice("IMAP_SECURITY", "ssl", {"ssl", "starttls", "none"})
        self.imap_user = _env("IMAP_USER")
        self.imap_password = os.getenv("IMAP_PASSWORD", "")
        self.imap_folder = _env("IMAP_FOLDER", "INBOX")
        self.imap_move_to = _env("IMAP_MOVE_TO")
        self.imap_poll_seconds = max(30, _int("IMAP_POLL_SECONDS", 120))
        # Für Sammel-/Catch-all-Postfächer: nur Mails an diese Adresse verarbeiten,
        # alles andere im Postfach bleibt unberührt.
        self.imap_recipient = _env("IMAP_RECIPIENT").lower()
        if self.imap_recipient and "@" not in self.imap_recipient:
            raise ValueError("IMAP_RECIPIENT must be an email address / IMAP_RECIPIENT muss eine E-Mail-Adresse sein")

        # Wer darf Mails ins CRM schicken? Zugleich deine eigenen Adressen (nie ein Kontakt).
        self.allowed_senders = _list("ALLOWED_SENDERS")
        # Weitere eigene Adressen, die nie als Kontakt angelegt werden (z. B. Alias-Adressen)
        self.own_addresses = _list("OWN_ADDRESSES")
        # Gefälschte Absender abweisen: Prüfvermerk (DMARC/DKIM) dieses Mailservers verlangen,
        # z. B. "hostinger.io". Leer = keine Prüfung.
        self.mail_auth_server = _env("MAIL_AUTH_SERVER").lower().strip(" .")

        # Alternative zu IMAP: Webhook (z. B. Cloudflare Email Worker)
        self.inbound_token = os.getenv("INBOUND_TOKEN", "").strip()

        # Recherche
        self.fetch_user_agent = _env("FETCH_USER_AGENT", DEFAULT_USER_AGENT)
        self.fetch_timeout = max(5, _int("FETCH_TIMEOUT", 15))

    @property
    def ai_language(self) -> str:
        """Sprache für Zusammenfassungen und Beschreibungen der KI."""
        return self.ai_language_setting or i18n.tr("Deutsch", "English")

    @property
    def ai_enabled(self) -> bool:
        return bool(self.openrouter_api_key)

    @property
    def imap_enabled(self) -> bool:
        return bool(self.imap_host and self.imap_user and self.imap_password)

    def sender_allowed(self, address: str) -> bool:
        return _matches(address, self.allowed_senders)

    def is_own(self, address: str) -> bool:
        address = (address or "").strip().lower()
        if address and address in (self.imap_user.lower(), self.imap_recipient):
            return True
        return _matches(address, self.allowed_senders) or _matches(address, self.own_addresses)

    @property
    def crm_address(self) -> str:
        """Adresse, an die du Mails weiterleitest."""
        return self.imap_recipient or self.imap_user

    @property
    def own_patterns(self) -> list[str]:
        items = list(dict.fromkeys(self.allowed_senders + self.own_addresses))
        for address in (self.imap_user.lower(), self.imap_recipient):
            if address and "@" in address and address not in items:
                items.append(address)
        return items


settings = Settings()
