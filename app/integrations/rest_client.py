"""urllib-based REST client; application tools never call simulator functions directly."""

from __future__ import annotations

import json
import math
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit


@dataclass
class ServiceResult:
    ok: bool
    status_code: int
    data: dict
    transient: bool = False


class BackendClient:
    def __init__(self, base_url: str, timeout: float = 3.0):
        parts = urlsplit(base_url)
        loopback = parts.hostname in {"localhost", "127.0.0.1", "::1"}
        if parts.scheme != "https" and not (parts.scheme == "http" and loopback):
            raise ValueError("Business-data backend must use HTTPS except on loopback")
        if not parts.netloc or parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError("Business-data backend URL is invalid")
        if not math.isfinite(timeout) or not 0.1 <= timeout <= 60:
            raise ValueError("REST_TIMEOUT_SECONDS must be between 0.1 and 60")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def health(self) -> ServiceResult:
        return self.request("GET", "/health")

    def request(self, method: str, path: str, params: dict | None = None, body: dict | None = None) -> ServiceResult:
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read(1_000_001)
                if len(raw) > 1_000_000:
                    return ServiceResult(False, 502, {"error": {"code": "RESPONSE_TOO_LARGE", "message": "Backend response exceeded the limit"}})
                payload = json.loads(raw.decode("utf-8"))
                if not isinstance(payload, dict):
                    return ServiceResult(False, 502, {"error": {"code": "INVALID_RESPONSE", "message": "Backend response must be a JSON object"}})
                return ServiceResult(True, response.status, payload)
        except urllib.error.HTTPError as exc:
            try:
                payload = json.loads(exc.read().decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                payload = {"error": {"code": "HTTP_ERROR", "message": str(exc)}}
            return ServiceResult(False, exc.code, payload, transient=exc.code >= 500)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return ServiceResult(False, 0, {"error": {"code": "SERVICE_UNAVAILABLE", "message": str(exc)}}, transient=True)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return ServiceResult(False, 502, {"error": {"code": "INVALID_RESPONSE", "message": "Backend returned invalid JSON"}})
