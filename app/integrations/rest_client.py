"""urllib-based REST client; application tools never call simulator functions directly."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any


@dataclass
class ServiceResult:
    ok: bool
    status_code: int
    data: dict
    transient: bool = False


class BackendClient:
    def __init__(self, base_url: str, timeout: float = 3.0):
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
                payload = json.loads(response.read().decode("utf-8"))
                return ServiceResult(True, response.status, payload)
        except urllib.error.HTTPError as exc:
            try:
                payload = json.loads(exc.read().decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                payload = {"error": {"code": "HTTP_ERROR", "message": str(exc)}}
            return ServiceResult(False, exc.code, payload, transient=exc.code >= 500)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return ServiceResult(False, 0, {"error": {"code": "SERVICE_UNAVAILABLE", "message": str(exc)}}, transient=True)
