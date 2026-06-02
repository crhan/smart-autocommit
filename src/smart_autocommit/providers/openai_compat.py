"""Generic OpenAI-compatible chat provider — stdlib ``urllib`` only.

Works against any ``/chat/completions`` endpoint (OpenAI, Together, Groq,
DashScope compatible-mode, a local llama.cpp server, …). We only ever send the
``user`` role, sidestepping the reasoning-model ``developer``-role 400 some
DashScope-compatible endpoints return.
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

from .. import _io
from .base import TextProvider

# A commit message is tiny; cap the body so a hostile/unbounded stream can't
# exhaust memory.
_MAX_BODY_BYTES = 256 * 1024


class OpenAITextProvider(TextProvider):
    def __init__(self, base_url: str, model: str, api_key: str | None):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key

    def complete(self, prompt: str, *, timeout: int = 45) -> str | None:
        if not self.api_key:
            _io.log("openai provider: no api key resolved, degrading", "warn")
            return None
        # urllib's `timeout` is per-socket-op, not wall-clock — a slow-drip server
        # could hang far past it. Run the request in a worker thread and enforce a
        # hard wall-clock deadline by abandoning the thread on expiry.
        result: list[str | None] = [None]

        def _worker() -> None:
            result[0] = self._request(prompt, timeout)

        worker = threading.Thread(target=_worker, daemon=True)
        worker.start()
        worker.join(timeout + 5)
        if worker.is_alive():
            _io.log(f"openai provider exceeded wall-clock deadline ({timeout}s), degrading", "warn")
            return None
        return result[0]

    def _request(self, prompt: str, timeout: int) -> str | None:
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
                data = json.loads(resp.read(_MAX_BODY_BYTES + 1)[:_MAX_BODY_BYTES].decode("utf-8"))
            content = data["choices"][0]["message"]["content"]
            # Some compatible endpoints return content: null (e.g. tool-call shapes).
            return content.strip() or None if isinstance(content, str) else None
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:200] if exc.fp else ""
            _io.log(f"openai provider HTTP {exc.code}: {detail}", "warn")
            return None
        except (urllib.error.URLError, TimeoutError) as exc:
            _io.log(f"openai provider unreachable/timeout: {exc}", "warn")
            return None
        except (KeyError, IndexError, ValueError, AttributeError, TypeError) as exc:
            _io.log(f"openai provider bad response: {exc}", "warn")
            return None


__all__ = ["OpenAITextProvider"]
