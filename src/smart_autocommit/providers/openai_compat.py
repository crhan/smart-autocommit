"""Generic OpenAI-compatible chat provider — stdlib ``urllib`` only.

Works against any ``/chat/completions`` endpoint (OpenAI, Together, Groq,
DashScope compatible-mode, a local llama.cpp server, …). We only ever send the
``user`` role, sidestepping the reasoning-model ``developer``-role 400 some
DashScope-compatible endpoints return.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

from .. import _io
from .base import TextProvider


class OpenAITextProvider(TextProvider):
    def __init__(self, base_url: str, model: str, api_key: str | None):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key

    def complete(self, prompt: str, *, timeout: int = 45) -> str | None:
        if not self.api_key:
            _io.log("openai provider: no api key resolved, degrading", "warn")
            return None
        url = f"{self.base_url}/chat/completions"
        body = json.dumps(
            {
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.3,
                "stream": False,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            content = data["choices"][0]["message"]["content"]
            return content.strip() or None
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:200] if exc.fp else ""
            _io.log(f"openai provider HTTP {exc.code}: {detail}", "warn")
            return None
        except (urllib.error.URLError, TimeoutError) as exc:
            _io.log(f"openai provider unreachable/timeout: {exc}", "warn")
            return None
        except (KeyError, IndexError, ValueError) as exc:
            _io.log(f"openai provider bad response: {exc}", "warn")
            return None


__all__ = ["OpenAITextProvider"]
