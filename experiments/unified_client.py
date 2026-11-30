"""Provider transport for the four-model, 4,096-token replication."""

import getpass
import http.client
import json
import os
import socket
import sys
import time
from contextlib import closing

from backend.auction_sim.sequential_api import DEEPSEEK_MODEL
from experiments import router_client
from experiments.router_client import RouterError

CAP = 4096
DEEPSEEK = "deepseek/" + DEEPSEEK_MODEL
MODELS = (DEEPSEEK, router_client.SONNET, router_client.GPT, router_client.GEMINI)
_deepseek_key = None


def authenticate(models):
    global _deepseek_key
    if any(model != DEEPSEEK for model in models):
        router_client.check_key()
    if DEEPSEEK in models:
        _deepseek_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
        if not _deepseek_key and sys.stdin.isatty():
            _deepseek_key = getpass.getpass("Official DeepSeek key (hidden input): ").strip()
        if not _deepseek_key:
            raise RouterError(0, "Official DeepSeek key is unavailable")
        data = _deepseek_request("GET", "/models")
        if DEEPSEEK_MODEL not in {m.get("id") for m in data.get("data", [])}:
            raise RouterError(0, "The configured model is unavailable at the official DeepSeek API")


def settings(model, max_tokens=CAP):
    if model not in MODELS or max_tokens != CAP:
        raise ValueError("Unified study requires its registered model and 4096-token limit")
    if model != DEEPSEEK:
        return router_client.settings(model, CAP)
    return {
        "model": DEEPSEEK_MODEL,
        "temperature": 0,
        "max_tokens": CAP,
        "thinking": {"type": "disabled"},
        "response_format": {"type": "json_object"},
    }


def _deepseek_request(method, path, body=None):
    if not _deepseek_key:
        raise RouterError(0, "Missing official DeepSeek credential")
    for attempt in range(4):
        try:
            with closing(http.client.HTTPSConnection("api.deepseek.com", timeout=150)) as conn:
                conn.request(
                    method,
                    path,
                    json.dumps(body) if body else None,
                    {
                        "Content-Type": "application/json",
                        "Authorization": "Bearer " + _deepseek_key,
                    },
                )
                response = conn.getresponse()
                code = response.status
                raw = response.read(524289)
            if code == 429 and attempt < 3:
                time.sleep(4 * 2**attempt)
                continue
            if code != 200 or len(raw) > 524288:
                raise RouterError(code, "Official DeepSeek request unsuccessful")
            return json.loads(raw)
        except socket.gaierror:
            if attempt == 3:
                raise RouterError(0, "transport failed: gaierror") from None
            time.sleep(2 + attempt)
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise RouterError(0, "Official DeepSeek transport: " + type(exc).__name__) from None


def decide(model, messages, *, max_tokens=CAP):
    options = settings(model, max_tokens)
    if model != DEEPSEEK:
        return router_client.decide(model, messages, max_tokens=CAP)
    data = _deepseek_request("POST", "/chat/completions", options | {"messages": messages})
    choices = data.get("choices") or []
    if len(choices) != 1:
        raise RouterError(200, "Expected one official DeepSeek completion")
    choice = choices[0]
    content = choice["message"].get("content") or ""
    if not isinstance(content, str) or _deepseek_key in content:
        raise RouterError(200, "Unexpected model output")
    return {
        "text": content,
        "request_settings": options,
        "provider": "DeepSeek official",
        "id": data.get("id"),
        "model": data.get("model"),
        "usage": data.get("usage") or {},
        "finish_reason": choice.get("finish_reason"),
    }
