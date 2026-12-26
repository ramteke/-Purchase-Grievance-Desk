"""Local OAuth sign-in and renewable ChatGPT-plan credentials."""

from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import logging
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any
from ctypes import wintypes

AUTHORIZE_URL = "https://auth.openai.com/api/accounts/authorize"
TOKEN_URL = "https://auth.openai.com/api/accounts/oauth/token"
RESOURCE = "https://api.openai.com/v1"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
ISSUER = "https://auth.openai.com"
DISCOVERY_URL = f"{ISSUER}/.well-known/openid-configuration"
LOGGER = logging.getLogger(__name__)
_CREDENTIAL_PREFIX = "PG-DPAPI-v1:"


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def _data_blob(value: bytes) -> tuple[_DataBlob, Any]:
    buffer = ctypes.create_string_buffer(value, len(value))
    blob = _DataBlob(len(value), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)))
    return blob, buffer


def _protect_credentials(value: str) -> str:
    """Protect serialized OAuth credentials for the current Windows user with DPAPI."""
    if os.name != "nt":
        raise RuntimeError("Protected ChatGPT credential storage requires Windows DPAPI")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    source, source_buffer = _data_blob(value.encode("utf-8"))
    entropy, entropy_buffer = _data_blob(b"PurchaseGrievanceAssistent.ChatGPT")
    destination = _DataBlob()
    crypt32.CryptProtectData.argtypes = [ctypes.POINTER(_DataBlob), wintypes.LPCWSTR, ctypes.POINTER(_DataBlob),
                                         wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(_DataBlob)]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    if not crypt32.CryptProtectData(ctypes.byref(source), "Purchase Grievance ChatGPT OAuth", ctypes.byref(entropy),
                                    None, None, 0x1, ctypes.byref(destination)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        protected = ctypes.string_at(destination.pbData, destination.cbData)
    finally:
        kernel32.LocalFree(destination.pbData)
        del source_buffer, entropy_buffer
    return _CREDENTIAL_PREFIX + base64.b64encode(protected).decode("ascii")


def _unprotect_credentials(value: str) -> str:
    if os.name != "nt":
        raise RuntimeError("Protected ChatGPT credential storage requires Windows DPAPI")
    try:
        encrypted = base64.b64decode(value[len(_CREDENTIAL_PREFIX):], validate=True)
    except (ValueError, base64.binascii.Error) as exc:
        raise RuntimeError("Saved ChatGPT credentials have an invalid protected format") from exc
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    source, source_buffer = _data_blob(encrypted)
    entropy, entropy_buffer = _data_blob(b"PurchaseGrievanceAssistent.ChatGPT")
    destination = _DataBlob()
    crypt32.CryptUnprotectData.argtypes = [ctypes.POINTER(_DataBlob), ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(_DataBlob),
                                           wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(_DataBlob)]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    if not crypt32.CryptUnprotectData(ctypes.byref(source), None, ctypes.byref(entropy), None, None, 0x1, ctypes.byref(destination)):
        raise RuntimeError("Windows DPAPI could not decrypt ChatGPT credentials for this user")
    try:
        return ctypes.string_at(destination.pbData, destination.cbData).decode("utf-8")
    finally:
        kernel32.LocalFree(destination.pbData)
        del source_buffer, entropy_buffer


def _b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


class ChatGPTAuth:
    """Owns this app's OAuth session; never reads Codex CLI credentials."""

    def __init__(self, credentials_path: str, port: int, app_name: str = "Purchase Grievance Desk"):
        self.path = Path(credentials_path).expanduser().resolve()
        self.redirect_uri = f"http://127.0.0.1:{port}/auth/callback"
        self.app_name = app_name
        self._attempt: dict[str, str] | None = None
        self._lock = threading.RLock()

    def begin(self) -> str:
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        verifier = _b64url(secrets.token_bytes(48))
        challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
        with self._lock:
            self._attempt = {"state": state, "nonce": nonce, "verifier": verifier}
        query = {
            "client_id": "dynamic_agent_client",
            "agent_name_hint": self.app_name,
            "ext_agent_host_id": self._host_id(),
            "response_type": "code",
            "redirect_uri": self.redirect_uri,
            "scope": SCOPES,
            "resource": RESOURCE,
            "state": state,
            "nonce": nonce,
            "code_challenge_method": "S256",
            "code_challenge": challenge,
        }
        return f"{AUTHORIZE_URL}?{urllib.parse.urlencode(query)}"

    def complete(self, query: dict[str, str]) -> dict:
        with self._lock:
            attempt = self._attempt
            self._attempt = None
        if attempt is None or not secrets.compare_digest(query.get("state", ""), attempt["state"]):
            raise ValueError("Sign-in state did not match. Start ChatGPT sign-in again.")
        if query.get("error"):
            raise ValueError("ChatGPT sign-in was cancelled or permission was declined.")
        code = query.get("code")
        client_id = query.get("client_id")
        if not code or not client_id or client_id == "dynamic_agent_client":
            raise ValueError("OpenAI did not complete app registration. Start ChatGPT sign-in again.")
        token_data = self._post_form(
            TOKEN_URL,
            {
                "grant_type": "authorization_code",
                "client_id": client_id,
                "code": code,
                "code_verifier": attempt["verifier"],
                "redirect_uri": self.redirect_uri,
                "resource": RESOURCE,
            },
        )
        scope = set(token_data.get("scope", "").split())
        if "chatgpt.tokens.use.direct" not in scope:
            raise ValueError("ChatGPT plan usage permission was not granted. Reconnect and allow plan usage.")
        try:
            identity = self._validate_id_token(token_data.get("id_token", ""), client_id, attempt["nonce"])
        except ImportError as exc:
            raise RuntimeError(
                "ChatGPT sign-in needs PyJWT. Install project dependencies with `python -m pip install -r requirements.txt`, then restart the app."
            ) from exc
        except Exception as exc:
            LOGGER.exception("OpenAI identity-token validation failed")
            raise ValueError(
                f"OpenAI identity-token validation failed ({type(exc).__name__}). Check the server console for details."
            ) from exc
        credentials = {
            "client_id": client_id,
            "subject": identity["sub"],
            "email": identity.get("email"),
            "id_token": token_data["id_token"],
            "access_token": token_data["access_token"],
            "refresh_token": token_data["refresh_token"],
            "expires_at": time.time() + int(token_data.get("expires_in", 3600)),
            "scope": sorted(scope),
        }
        self._save(credentials)
        return {"email": credentials["email"]}

    def status(self) -> dict:
        credentials = self._load()
        return {"connected": bool(credentials), "email": credentials.get("email") if credentials else None}

    def get_access_token(self) -> str:
        with self._lock:
            credentials = self._load()
            if not credentials:
                raise RuntimeError("Sign in with ChatGPT from the dashboard before starting an investigation")
            if credentials["expires_at"] > time.time() + 60:
                return credentials["access_token"]
            refreshed = self._post_form(
                TOKEN_URL,
                {
                    "grant_type": "refresh_token",
                    "client_id": credentials["client_id"],
                    "refresh_token": credentials["refresh_token"],
                    "resource": RESOURCE,
                },
            )
            credentials.update(
                access_token=refreshed["access_token"],
                refresh_token=refreshed.get("refresh_token", credentials["refresh_token"]),
                expires_at=time.time() + int(refreshed.get("expires_in", 3600)),
                id_token=refreshed.get("id_token", credentials["id_token"]),
            )
            self._save(credentials)
            return credentials["access_token"]

    def list_models(self) -> list[dict]:
        request = urllib.request.Request(
            f"{RESOURCE}/models",
            headers={"Authorization": f"Bearer {self.get_access_token()}", "Accept": "application/json"},
        )
        data = self._read_json(request)
        return [model for model in data.get("models", []) if model.get("visibility") == "list"]

    def disconnect(self) -> None:
        with self._lock:
            credentials = self._load()
            if not credentials:
                return
            try:
                discovery = self._read_json(urllib.request.Request(DISCOVERY_URL))
                self._post_form(
                    discovery["revocation_endpoint"],
                    {
                        "token": credentials["refresh_token"],
                        "token_type_hint": "refresh_token",
                        "client_id": credentials["client_id"],
                    },
                )
            finally:
                self.path.unlink(missing_ok=True)

    def _host_id(self) -> str:
        host_path = self.path.with_name("chatgpt-host-id")
        host_path.parent.mkdir(parents=True, exist_ok=True)
        if host_path.is_file():
            return host_path.read_text(encoding="utf-8").strip()
        host_id = f"urn:uuid:{uuid.uuid4()}"
        self._write_private(host_path, host_id)
        return host_id

    def _load(self) -> dict | None:
        if not self.path.is_file():
            return None
        try:
            raw = self.path.read_text(encoding="utf-8")
            if raw.startswith(_CREDENTIAL_PREFIX):
                value = json.loads(_unprotect_credentials(raw))
            else:
                # Migrate legacy plaintext only if protected replacement succeeds.
                value = json.loads(raw)
                if isinstance(value, dict):
                    self._save(value)
        except (OSError, json.JSONDecodeError, RuntimeError, ValueError) as exc:
            raise RuntimeError("Saved ChatGPT credentials cannot be read") from exc
        return value if isinstance(value, dict) else None

    def _save(self, credentials: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        protected = _protect_credentials(json.dumps(credentials, ensure_ascii=False))
        self._write_private(self.path, protected)

    @staticmethod
    def _write_private(path: Path, text: str) -> None:
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(text, encoding="utf-8")
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        temporary.replace(path)

    @staticmethod
    def _post_form(url: str, values: dict[str, str]) -> dict:
        request = urllib.request.Request(
            url,
            data=urllib.parse.urlencode(values).encode("ascii"),
            headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
            method="POST",
        )
        return ChatGPTAuth._read_json(request)

    @staticmethod
    def _read_json(request: urllib.request.Request) -> dict:
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                value = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"OpenAI authentication request failed (HTTP {exc.code}): {detail}") from exc
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"OpenAI authentication request failed: {exc}") from exc
        if not isinstance(value, dict):
            raise RuntimeError("OpenAI returned an invalid authentication response")
        return value

    @staticmethod
    def _validate_id_token(token: str, client_id: str, nonce: str) -> dict[str, Any]:
        import jwt
        from jwt import PyJWKClient

        if not token:
            raise ValueError("OpenAI did not return an identity token")
        discovery = ChatGPTAuth._read_json(urllib.request.Request(DISCOVERY_URL))
        jwks_client = PyJWKClient(discovery["jwks_uri"])
        signing_key = jwks_client.get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            audience=client_id,
            issuer=ISSUER,
            options={"require": ["exp", "iat", "sub", "nonce"]},
        )
        if not secrets.compare_digest(str(claims.get("nonce", "")), nonce):
            raise ValueError("OpenAI identity token nonce did not match this sign-in")
        return claims
