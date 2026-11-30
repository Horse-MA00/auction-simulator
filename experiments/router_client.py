"""OpenRouter transport for prespecified auction bidders."""

import getpass
import http.client
import json
import os
import socket
import sys
import threading
import time
from contextlib import closing

GPT = "openai/gpt-4o-2024-11-20"
SONNET = "anthropic/claude-sonnet-4.5"
GEMINI = "google/gemini-3.1-pro-preview"
MODELS = (GPT, SONNET, GEMINI)
_KEY = None
_gpt_lock = threading.Lock()
_last_started = {}


class RouterError(RuntimeError):
    def __init__(self, status, message):
        self.status = status
        super().__init__(f"OpenRouter {status}: {message}")


def settings(model, max_tokens):
    if model not in MODELS or not isinstance(max_tokens, int) or not 0 < max_tokens <= 4096:
        raise ValueError("Unexpected study model or output limit")
    body = {"model": model, "max_tokens": max_tokens, "response_format": {"type": "json_object"}}
    body["temperature"] = 0
    if model == SONNET:
        body["reasoning"] = {"effort": "none", "exclude": True}
    elif model == GEMINI:
        body["reasoning"] = {"effort": "low", "exclude": True}
    return body


def _key():
    global _KEY
    if _KEY is None:
        _KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()
        if not _KEY and sys.stdin.isatty():
            _KEY = getpass.getpass("OpenRouter key (hidden input): ").strip()
        if not _KEY:
            raise RouterError(0, "OPENROUTER_API_KEY is unavailable")
    return _KEY


def _query(method, path, payload=None):
    key = _key()
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
    body = None if payload is None else json.dumps(payload).encode()
    try:
        with closing(http.client.HTTPSConnection("openrouter.ai", timeout=90)) as conn:
            for attempt in range(4):
                try:
                    conn.connect()
                    break
                except socket.gaierror:
                    if attempt == 3:
                        raise
                    time.sleep(1 + attempt)
            conn.request(method, path, body=body, headers=headers)
            res = conn.getresponse()
            code = res.status
            raw = res.read(512 * 1024 + 1)
    except (OSError, http.client.HTTPException) as exc:
        raise RouterError(0, "transport failed: " + type(exc).__name__) from None
    if len(raw) > 512 * 1024:
        raise RouterError(code, "response exceeded byte limit")
    # Do not write sensitive fields, arbitrary HTTP errors or hidden reasoning to a ledger.
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeError):
        raise RouterError(code, "non-JSON response") from None
    if not isinstance(data, dict):
        raise RouterError(code, "unexpected response format")
    err = data.get("error")
    if code != 200 or isinstance(err, dict):
        msg = err.get("message", "") if isinstance(err, dict) else ""
        status = err.get("code", code) if isinstance(err, dict) else code
        raise RouterError(
            status if isinstance(status, int) else code, str(msg).replace(key, "[redacted]")[:320]
        )
    return data


def check_key():
    result = _query("GET", "/api/v1/key")
    if not isinstance(result.get("data"), dict):
        raise RouterError(0, "credential check returned an unexpected response")


def decide(model, messages, *, max_tokens):
    body = settings(model, max_tokens) | {"messages": messages}
    for attempt in range(3):
        if model == GPT:
            # This account's GPT-4o endpoint permits 20 requests per minute.
            with _gpt_lock:
                time.sleep(max(0, _last_started.get(model, 0) + 3.2 - time.monotonic()))
                _last_started[model] = time.monotonic()
        try:
            data = _query("POST", "/api/v1/chat/completions", body)
            break
        except RouterError as exc:
            if exc.status != 429 or attempt == 2:
                raise
            time.sleep(62 if "new-account-rpm" in str(exc) else 3 * (2**attempt))
    choices = data.get("choices")
    if not isinstance(choices, list) or len(choices) != 1:
        raise RouterError(200, "expected one completion")
    choice = choices[0]
    message = choice.get("message") or {}
    text = message.get("content")
    if text is None:
        text = ""
    if not isinstance(text, str) or _key() in text:
        raise RouterError(200, "invalid final answer")
    return {
        "text": text,
        "usage": data.get("usage") or {},
        "model": data.get("model"),
        "request_settings": {k: v for k, v in body.items() if k != "messages"},
        "provider": data.get("provider"),
        "id": data.get("id"),
        "finish_reason": choice.get("finish_reason"),
    }
