"""App-only Microsoft Graph authentication for the external Teams plugin."""

from __future__ import annotations

import asyncio
import math
import re
import time
from dataclasses import dataclass, field

import httpx

_DEFAULT_AUTHORITY = "https://login.microsoftonline.com"
_DEFAULT_SCOPE = "https://graph.microsoft.com/.default"
_ENTRA_AUTHORITIES = {_DEFAULT_AUTHORITY, "https://login.windows.net"}
_TENANT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}\Z")


class GraphConfigError(ValueError):
    """Invalid profile settings, without the supplied values."""


@dataclass(frozen=True)
class GraphCredentials:
    tenant_id: str
    client_id: str
    client_secret: str = field(repr=False)
    scope: str = _DEFAULT_SCOPE
    authority_url: str = _DEFAULT_AUTHORITY

    def __post_init__(self):
        if not all((self.tenant_id, self.client_id, self.client_secret, self.scope)):
            raise GraphConfigError("Missing Microsoft Graph configuration for this profile.")
        if not _TENANT_ID.fullmatch(self.tenant_id):
            raise GraphConfigError("This profile has an invalid Graph tenant ID.")
        if self.authority_url.rstrip("/") not in _ENTRA_AUTHORITIES:
            raise GraphConfigError("The Graph authority must be a Microsoft Entra login endpoint.")


class GraphAuthError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class MicrosoftGraphTokenProvider:
    """Cache a single credential's token in memory for the owning profile."""

    def __init__(self, credentials: GraphCredentials, *, client: httpx.AsyncClient | None = None):
        self._credentials = credentials
        self._client = client
        self._token = ""
        self._refresh_at = 0.0
        self._lock = asyncio.Lock()

    async def get_access_token(self, *, force_refresh: bool = False) -> str:
        previous_token = self._token
        async with self._lock:
            if time.monotonic() < self._refresh_at and (not force_refresh or self._token != previous_token):
                return self._token

            self._refresh_at = 0.0
            if self._client is None:
                async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
                    response = await self._request_token(client)
            else:
                response = await self._request_token(self._client)

            if not response.is_success:
                raise GraphAuthError("Microsoft Entra rejected the Graph token request.", status_code=response.status_code)
            try:
                payload = response.json()
                token = payload["access_token"]
                expires_in = float(payload["expires_in"])
                if (not isinstance(token, str) or not token or any(c.isspace() for c in token)
                        or not math.isfinite(expires_in) or expires_in <= 0):
                    raise ValueError
            except (KeyError, TypeError, ValueError, OverflowError):
                raise GraphAuthError("Microsoft Entra returned invalid Graph token metadata.") from None

            self._token = token
            self._refresh_at = time.monotonic() + expires_in - min(60, expires_in / 2)
            return token

    async def _request_token(self, client: httpx.AsyncClient) -> httpx.Response:
        credentials = self._credentials
        authority = credentials.authority_url.rstrip("/")
        request = client.build_request("POST", f"{authority}/{credentials.tenant_id}/oauth2/v2.0/token", data={
            "grant_type": "client_credentials",
            "client_id": credentials.client_id,
            "client_secret": credentials.client_secret,
            "scope": credentials.scope,
        })
        request.headers.pop("Authorization", None)
        request.headers.pop("Cookie", None)
        try:
            return await client.send(request, auth=None, follow_redirects=False)
        except httpx.HTTPError:
            raise GraphAuthError("Could not connect to Microsoft Entra for Graph authentication.") from None
