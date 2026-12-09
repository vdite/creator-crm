"""Echtheit des Absenders über den Prüfvermerk des eigenen Mailservers.

Der empfangende Mailserver (z. B. Hostinger) prüft SPF/DKIM/DMARC und schreibt das Ergebnis als
"Authentication-Results" ganz oben in den Kopf. Vertraut wird nur dem obersten Vermerk und nur,
wenn er vom eingestellten Server stammt (MAIL_AUTH_SERVER) – weiter unten kann ein Absender
beliebige Vermerke selbst hineinschreiben.
"""
import re
from dataclasses import dataclass, field

from .enrich import registered_domain
from .i18n import tr


@dataclass
class Verdict:
    server: str = ""
    dmarc: str = ""
    dkim_pass: list[str] = field(default_factory=list)
    trusted: bool = False
    verified: bool = False

    def label(self) -> str:
        parts = [f"dmarc={self.dmarc}" if self.dmarc else tr("kein DMARC-Ergebnis", "no DMARC result")]
        if self.dkim_pass:
            parts.append("dkim=pass")
        return f"{', '.join(parts)} {tr('laut', 'according to')} {self.server or '?'}"


def _aligned(domain: str, from_domain: str) -> bool:
    domain, from_domain = domain.lower().strip(" .\"'"), from_domain.lower().strip()
    return bool(domain and from_domain) and registered_domain(domain) == registered_domain(from_domain)


def evaluate(auth_results: list[str], sender: str, trusted_server: str) -> Verdict | None:
    if not auth_results:
        return None
    top = " ".join(str(auth_results[0]).split())
    server = top.split(";", 1)[0].strip().split(" ")[0].lower() if top else ""
    trusted_server = trusted_server.lower().strip(" .")
    trusted = bool(trusted_server) and (server == trusted_server or server.endswith("." + trusted_server))
    from_domain = sender.rsplit("@", 1)[1] if "@" in sender else ""
    dmarc = re.search(r"\bdmarc=(\w+)(?:[^;]*?\bheader\.from=([^\s;]+))?", top, re.IGNORECASE)
    dkim_pass = re.findall(r"\bdkim=pass\b[^;]*?\bheader\.d=([^\s;]+)", top, re.IGNORECASE)
    dmarc_ok = bool(dmarc) and dmarc.group(1).lower() == "pass" and (
        not dmarc.group(2) or _aligned(dmarc.group(2), from_domain))
    dkim_ok = any(_aligned(d, from_domain) for d in dkim_pass)
    return Verdict(
        server=server,
        dmarc=dmarc.group(1).lower() if dmarc else "",
        dkim_pass=dkim_pass,
        trusted=trusted,
        verified=trusted and (dmarc_ok or dkim_ok),
    )
