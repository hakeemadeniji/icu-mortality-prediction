"""
FHIR R4 client for the EHR (IF-06 reads, IF-07 write-back), authorised with SMART
Backend Services 2.2.0: OAuth 2.0 client-credentials grant with a signed JWT client
assertion (private_key_jwt, RS384). The public key is published at
/.well-known/jwks.json for the hospital to register.

If FHIR_PRIVATE_KEY_PATH is empty the client calls the server without a token (for an
open test server such as the HAPI FHIR container in deploy/).
"""

from __future__ import annotations

import asyncio
import base64
import logging
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
import jwt
from cryptography.hazmat.primitives import serialization

log = logging.getLogger("icu_mp.fhir")

# Statuses a vendor returns when it is busy or a gateway in front of it timed out. Observed on the
# Oracle Health open sandbox: 504 after 55 s on a Condition search. Reads are idempotent, so retry.
RETRY_STATUS = {429, 502, 503, 504}
MAX_RETRIES = 2
MAX_RETRY_WAIT = 10.0


def _b64u(n: int) -> str:
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def public_jwks(private_key_path: str, kid: str) -> Dict[str, Any]:
    """JWKS document with the public half of the backend-services key."""
    if not private_key_path or not Path(private_key_path).exists():
        return {"keys": []}
    key = serialization.load_pem_private_key(Path(private_key_path).read_bytes(), password=None)
    pub = key.public_key().public_numbers()
    return {"keys": [{"kty": "RSA", "kid": kid, "use": "sig", "alg": "RS384", "key_ops": ["verify"],
                      "n": _b64u(pub.n), "e": _b64u(pub.e)}]}


def _retry_wait(r: httpx.Response, attempt: int) -> float:
    try:
        return max(0.0, min(float(r.headers.get("Retry-After", "")), MAX_RETRY_WAIT))
    except ValueError:
        return min(2.0 ** attempt, MAX_RETRY_WAIT)


def _outcome_text(r: httpx.Response) -> str:
    """First OperationOutcome issue text (``details.text`` or ``diagnostics``), else a short body excerpt."""
    try:
        b = r.json()
        if isinstance(b, dict) and b.get("resourceType") == "OperationOutcome":
            for i in b.get("issue") or []:
                t = (i.get("details") or {}).get("text") or i.get("diagnostics")
                if t:
                    return str(t)[:300]
        if isinstance(b, dict) and b.get("message"):   # Oracle Health's gateway answers {"code":401,"message":...}
            return str(b["message"])[:300]
    except ValueError:
        pass
    return (r.text or "")[:200]


class FhirClient:
    def __init__(self, base_url: str, *, client_id: str = "", private_key_path: str = "", kid: str = "",
                 scopes: str = "", timeout: float = 30.0):
        self.base = base_url.rstrip("/")
        self.client_id, self.kid, self.scopes = client_id, kid, scopes
        self._key = Path(private_key_path).read_bytes() if private_key_path else None
        self._token: Optional[str] = None
        self._token_exp = 0.0
        self._token_url: Optional[str] = None
        self.http = httpx.AsyncClient(timeout=timeout, headers={"Accept": "application/fhir+json"})

    async def close(self) -> None:
        await self.http.aclose()

    # -- auth --------------------------------------------------------------------
    async def _discover(self) -> str:
        if not self._token_url:
            r = await self.http.get(f"{self.base}/.well-known/smart-configuration")
            r.raise_for_status()
            self._token_url = r.json()["token_endpoint"]
        return self._token_url

    def client_assertion(self, token_url: str) -> str:
        now = int(time.time())
        claims = {"iss": self.client_id, "sub": self.client_id, "aud": token_url,
                  "exp": now + 300, "jti": str(uuid.uuid4())}
        return jwt.encode(claims, self._key, algorithm="RS384", headers={"kid": self.kid, "typ": "JWT"})

    async def _headers(self) -> Dict[str, str]:
        if not self._key:
            return {}
        if not self._token or time.time() > self._token_exp - 60:
            url = await self._discover()
            r = await self.http.post(url, data={
                "grant_type": "client_credentials", "scope": self.scopes,
                "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
                "client_assertion": self.client_assertion(url)})
            r.raise_for_status()
            tok = r.json()
            self._token = tok["access_token"]
            self._token_exp = time.time() + int(tok.get("expires_in", 300))
        return {"Authorization": f"Bearer {self._token}"}

    # -- REST ----------------------------------------------------------------------
    async def _get(self, url: str, params: Optional[Dict[str, Any]] = None) -> httpx.Response:
        """GET with a bounded retry on 429/502/503/504 and on timeouts (honours Retry-After).

        A failure raises ``httpx.HTTPStatusError`` whose message carries the server's
        OperationOutcome text, so the review queue shows why a vendor refused.
        """
        for attempt in range(MAX_RETRIES + 1):
            try:
                r = await self.http.get(url, params=params, headers=await self._headers())
            except httpx.TimeoutException:
                if attempt == MAX_RETRIES:
                    raise
                await asyncio.sleep(min(2.0 ** attempt, MAX_RETRY_WAIT))
                continue
            if r.status_code in RETRY_STATUS and attempt < MAX_RETRIES:
                await asyncio.sleep(_retry_wait(r, attempt))
                continue
            if r.is_error:
                raise httpx.HTTPStatusError(f"{r.status_code} from {r.request.url.path}: {_outcome_text(r)}",
                                            request=r.request, response=r)
            return r
        raise RuntimeError("unreachable")  # pragma: no cover

    async def read(self, ref: str) -> Dict[str, Any]:
        return (await self._get(f"{self.base}/{ref}")).json()

    async def search(self, rtype: str, params: Dict[str, Any], max_pages: int = 10) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        url: Optional[str] = f"{self.base}/{rtype}"
        p: Optional[Dict[str, Any]] = params
        for page in range(max_pages):
            b = (await self._get(url, p)).json()
            out += [e["resource"] for e in b.get("entry", []) if e.get("resource", {}).get("resourceType") == rtype]
            url = next((l["url"] for l in b.get("link", []) if l.get("relation") == "next"), None)
            p = None
            if not url:
                break
            if page == max_pages - 1:
                # Which results are dropped depends on the server's order (no _sort is sent): Oracle
                # Health documents newest first for Observation; other servers may order differently.
                log.warning("FHIR search %s stopped after %d pages; the remaining results were not read",
                            rtype, max_pages)
        return out

    async def transaction(self, bundle: Dict[str, Any]) -> Dict[str, Any]:
        r = await self.http.post(self.base, json=bundle, headers={
            **await self._headers(), "Content-Type": "application/fhir+json"})
        r.raise_for_status()
        return r.json()

    async def create(self, resource: Dict[str, Any]) -> Dict[str, Any]:
        r = await self.http.post(f"{self.base}/{resource['resourceType']}", json=resource, headers={
            **await self._headers(), "Content-Type": "application/fhir+json"})
        r.raise_for_status()
        return r.json()

    async def patient_context(self, patient_id: str, hours: int = 24, max_pages: int = 10) -> List[Dict[str, Any]]:
        """Everything the pipeline needs for one patient (US Core searches)."""
        since = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        pid = patient_id.split("/")[-1]
        res: List[Dict[str, Any]] = [await self.read(f"Patient/{pid}")]
        for cat in ("vital-signs", "laboratory"):
            res += await self.search("Observation", {"patient": pid, "category": cat, "date": f"ge{since}",
                                                     "_count": 200}, max_pages)
        res += await self.search("Condition", {"patient": pid, "clinical-status": "active", "_count": 100}, max_pages)
        res += await self.search("MedicationAdministration", {"patient": pid, "effective-time": f"ge{since}",
                                                               "_count": 100}, max_pages)
        return res
