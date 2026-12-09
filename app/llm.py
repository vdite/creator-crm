"""OpenRouter-Anbindung: strukturierte Antworten, optional mit Websuche."""
import json
import logging
import re

import httpx

from . import db
from .config import settings
from .i18n import tr

log = logging.getLogger("crm.llm")


class LLMError(Exception):
    def __init__(self, message: str, transient: bool = False) -> None:
        super().__init__(message)
        self.transient = transient


def enabled() -> bool:
    return settings.ai_enabled


def _headers() -> dict:
    # Bewusst ohne HTTP-Referer: die (oft interne) Adresse der Instanz geht OpenRouter nichts an.
    return {"Authorization": f"Bearer {settings.openrouter_api_key}", "Content-Type": "application/json"}


def _provider() -> dict:
    return {"data_collection": settings.ai_data_collection}


def _post(path: str, payload: dict, timeout: float = 120) -> httpx.Response:
    try:
        return httpx.post(f"{settings.openrouter_base_url}{path}", json=payload, headers=_headers(), timeout=timeout)
    except httpx.HTTPError as exc:
        raise LLMError(tr("OpenRouter nicht erreichbar", "OpenRouter unreachable") + f": {exc}", transient=True) from exc


def _raise_for(resp: httpx.Response) -> None:
    if resp.status_code < 400:
        return
    try:
        detail = resp.json().get("error", {}).get("message", "")
    except ValueError:
        detail = resp.text[:200]
    if resp.status_code == 401:
        raise LLMError(tr("OpenRouter: API-Key ungültig", "OpenRouter: invalid API key"))
    if resp.status_code == 402:
        raise LLMError(tr("OpenRouter: Guthaben aufgebraucht", "OpenRouter: out of credits"))
    transient = resp.status_code in (408, 409, 425, 429) or resp.status_code >= 500
    raise LLMError(f"OpenRouter HTTP {resp.status_code}: {detail}".strip(), transient=transient)


def _record(purpose: str, data: dict) -> None:
    usage = data.get("usage") or {}
    try:
        db.record_usage(
            purpose,
            str(data.get("model") or settings.openrouter_model),
            int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0),
            int(usage.get("completion_tokens") or usage.get("output_tokens") or 0),
            float(usage.get("cost") or 0),
        )
    except Exception:  # noqa: BLE001 – Kostenprotokoll darf nie die Verarbeitung stoppen
        log.exception("Konnte KI-Nutzung nicht protokollieren")


def parse_json(text: str) -> dict:
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE).strip()
    try:
        value = json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise LLMError(tr("KI-Antwort enthielt kein JSON", "AI response contained no JSON")) from None
        try:
            value = json.loads(text[start:end + 1])
        except ValueError as exc:
            raise LLMError(tr("KI-Antwort war kein gültiges JSON", "AI response was not valid JSON")) from exc
    if not isinstance(value, dict):
        raise LLMError(tr("KI-Antwort war kein JSON-Objekt", "AI response was not a JSON object"))
    return value


def _message_text(content) -> str:
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict))
    return content or ""


def chat_json(system: str, user: str, *, purpose: str, schema: dict | None = None,
              max_tokens: int = 4000) -> dict:
    """Anfrage mit JSON-Antwort. Nutzt ein JSON-Schema, wenn das Modell es unterstützt."""
    if not enabled():
        raise LLMError(tr("OPENROUTER_API_KEY ist nicht gesetzt", "OPENROUTER_API_KEY is not set"))
    payload = {
        "model": settings.openrouter_model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "max_tokens": max_tokens,
        "provider": _provider(),
    }
    if schema:
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": purpose, "strict": True, "schema": schema},
        }
    resp = _post("/chat/completions", payload)
    if resp.status_code == 400 and schema:
        # Modell kann kein JSON-Schema – dann reicht die Anweisung im Prompt
        log.info("Modell %s ohne JSON-Schema-Unterstützung, versuche es ohne", settings.openrouter_model)
        payload.pop("response_format")
        resp = _post("/chat/completions", payload)
    _raise_for(resp)
    data = resp.json()
    if data.get("error"):
        raise LLMError(f"OpenRouter: {data['error'].get('message', tr('Fehler', 'error'))}", transient=True)
    _record(purpose, data)
    try:
        content = _message_text(data["choices"][0]["message"].get("content"))
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError(tr("Unerwartete Antwort von OpenRouter", "Unexpected response from OpenRouter"), transient=True) from exc
    return parse_json(content)


def _collect_sources(annotations) -> list[str]:
    urls = []
    for a in annotations or []:
        if isinstance(a, dict):
            url = (a.get("url_citation") or a).get("url")
            if url and url not in urls:
                urls.append(url)
    return urls


def web_json(system: str, user: str, *, purpose: str, max_results: int = 5) -> tuple[dict, list[str]]:
    """Anfrage mit Websuche. Liefert (JSON, Quellen-URLs)."""
    if not enabled():
        raise LLMError(tr("OPENROUTER_API_KEY ist nicht gesetzt", "OPENROUTER_API_KEY is not set"))
    # Aktueller Weg: Server-Tool über die Responses-API
    payload = {
        "model": settings.openrouter_model,
        "instructions": system,
        "input": user,
        "tools": [{"type": "openrouter:web_search", "parameters": {"max_results": max_results}}],
        "max_tool_calls": 3,
        "max_output_tokens": 4000,
        "provider": _provider(),
    }
    resp = _post("/responses", payload, timeout=180)
    if resp.status_code in (400, 404, 405):
        return _web_json_plugin(system, user, purpose=purpose, max_results=max_results)
    _raise_for(resp)
    data = resp.json()
    if data.get("error"):
        raise LLMError(f"OpenRouter: {data['error'].get('message', tr('Fehler', 'error'))}", transient=True)
    _record(purpose, data)
    text, sources = "", []
    for item in data.get("output") or []:
        if item.get("type") != "message":
            continue
        for part in item.get("content") or []:
            if part.get("type") in ("output_text", "text"):
                text += part.get("text", "")
                sources += _collect_sources(part.get("annotations"))
    if not text and data.get("output_text"):
        text = data["output_text"]
    return parse_json(text), list(dict.fromkeys(sources))


def _web_json_plugin(system: str, user: str, *, purpose: str, max_results: int) -> tuple[dict, list[str]]:
    """Älterer Weg (Web-Plugin), falls die Responses-API nicht verfügbar ist."""
    payload = {
        "model": settings.openrouter_model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "plugins": [{"id": "web", "max_results": max_results}],
        "max_tokens": 4000,
        "provider": _provider(),
    }
    resp = _post("/chat/completions", payload, timeout=180)
    _raise_for(resp)
    data = resp.json()
    if data.get("error"):
        raise LLMError(f"OpenRouter: {data['error'].get('message', tr('Fehler', 'error'))}", transient=True)
    _record(purpose, data)
    try:
        message = data["choices"][0]["message"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError(tr("Unerwartete Antwort von OpenRouter", "Unexpected response from OpenRouter"), transient=True) from exc
    return parse_json(_message_text(message.get("content"))), _collect_sources(message.get("annotations"))
