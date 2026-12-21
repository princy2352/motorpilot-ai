"""Optional local-model adapter (Ollama HTTP API on the loopback interface only).

No API key, no cloud endpoint: the host must resolve to this machine. If the
Ollama daemon or the model is unavailable the caller gets a structured error
and the workflow falls back to manual/offline modes. Latency, model id and
token counts are recorded only from the actual response.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urlparse

DEFAULT_HOST = "http://127.0.0.1:11434"
DEFAULT_MODEL = "qwen3:8b"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


class LlmUnavailable(RuntimeError):
    pass


@dataclass
class LlmResponse:
    model: str
    content: str
    latency_s: float
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    options: dict = field(default_factory=dict)


class OllamaClient:
    def __init__(self, model: str = DEFAULT_MODEL, host: str = DEFAULT_HOST, timeout_s: float = 600.0) -> None:
        parsed = urlparse(host)
        if parsed.scheme != "http" or parsed.hostname not in LOOPBACK:
            raise ValueError("only a local (loopback) Ollama endpoint is allowed")
        self.model, self.host, self.timeout_s = model, host.rstrip("/"), timeout_s

    def _request(self, path: str, payload: dict | None = None, timeout: float | None = None) -> dict:
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(self.host + path, data=data, method="POST" if data else "GET",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout_s) as resp:  # noqa: S310 - loopback only
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            raise LlmUnavailable(f"Ollama request to {path} failed: {exc}") from exc

    def available_models(self) -> list[str]:
        return [m["name"] for m in self._request("/api/tags", timeout=5).get("models", [])]

    def check(self) -> None:
        models = self.available_models()
        if self.model not in models:
            raise LlmUnavailable(f"model {self.model!r} not installed locally (have: {models})")

    def chat_json(self, system: str, user: str, *, json_schema: dict | None = None, seed: int = 7,
                  num_ctx: int = 16384) -> LlmResponse:
        options = {"temperature": 0, "seed": seed, "num_ctx": num_ctx}
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "stream": False,
            "format": json_schema or "json",
            "options": options,
            "think": False,
        }
        t0 = time.perf_counter()
        body = self._request("/api/chat", payload)
        latency = time.perf_counter() - t0
        return LlmResponse(model=body.get("model", self.model), content=body.get("message", {}).get("content", ""),
                           latency_s=round(latency, 2), prompt_tokens=body.get("prompt_eval_count"),
                           completion_tokens=body.get("eval_count"), options=options)
