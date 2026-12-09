"""Sprache der Oberfläche und der Meldungen (Deutsch oder Englisch).

Texte stehen zweisprachig direkt an der Stelle, an der sie gebraucht werden: ``tr("Deutsch", "English")``.
Die Sprache gilt für die ganze App, weil auch der Hintergrund-Thread Meldungen schreibt (Eingang,
Recherche). Container-Logs bleiben deutsch.
"""
from __future__ import annotations

LANGUAGES = ("de", "en")
DEFAULT_KEY = "language_default"

# Bis zum Start (resolve) deutsch – so verhalten sich Tests und Skripte wie bisher
_lang = "de"


def set_language(lang: str) -> None:
    global _lang
    _lang = lang if lang in LANGUAGES else "de"


def language() -> str:
    return _lang


def tr(de: str, en: str) -> str:
    """Deutsche oder englische Variante, je nach eingestellter Sprache."""
    return en if _lang == "en" else de


def parse(value: str) -> str:
    """'de', 'DE', 'de_DE.UTF-8', 'de:en' -> 'de'. Leer -> ''. Unbekannt -> ValueError."""
    value = (value or "").strip().lower()
    if not value:
        return ""
    code = value.split(":")[0].split("_")[0].split("-")[0].split(".")[0]
    if code not in LANGUAGES:
        raise ValueError(value)
    return code


def resolve(configured: str, get_state, set_state, has_data) -> str:
    """Aktive Sprache festlegen: LANGUAGE aus der Umgebung gewinnt. Ohne sie bleiben bestehende
    Installationen (bis 2026-11 nur deutsch) deutsch, neue starten englisch. Die Wahl wird gespeichert."""
    lang = configured
    if not lang:
        lang = get_state(DEFAULT_KEY) or ""
        if lang not in LANGUAGES:
            lang = "de" if has_data() else "en"
            set_state(DEFAULT_KEY, lang)
    set_language(lang)
    return lang
