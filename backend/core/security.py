"""
Authentication and authorisation.

AUTH_MODE=dev    every call is accepted as user "dev-user" (local development only;
                 startup logs a warning).
AUTH_MODE=oidc   a bearer token from the hospital IdP or the EHR's SMART authorisation
                 server is required and verified against the issuer's JWKS (signature,
                 issuer, audience, expiry). SMART scopes in the token gate each route.

CDS Hooks calls (IF-08) carry their own JWT signed by the EHR; it is verified against the
JWKS of an issuer listed in CDS_TRUSTED_ISSUERS, with aud = the service URL invoked.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Optional, Set

import httpx
import jwt
from fastapi import Depends, HTTPException, Request

from core.config import settings

log = logging.getLogger("icu_mp.security")


@dataclass
class Principal:
    sub: str
    scopes: Set[str] = field(default_factory=set)
    issuer: str = ""

    def allows(self, scope: str) -> bool:
        if "*" in self.scopes or scope in self.scopes:
            return True
        # SMART v2: user/Observation.rs also satisfies user/Observation.r
        rtype, _, perms = scope.rpartition(".")
        return any(s.startswith(rtype + ".") and set(perms) <= set(s.rpartition(".")[2]) for s in self.scopes)


@lru_cache(maxsize=8)
def _jwks_client(jwks_url: str) -> jwt.PyJWKClient:
    return jwt.PyJWKClient(jwks_url, cache_keys=True, lifespan=3600)


@lru_cache(maxsize=4)
def _oidc_jwks_url(issuer: str) -> str:
    r = httpx.get(issuer.rstrip("/") + "/.well-known/openid-configuration", timeout=10)
    r.raise_for_status()
    return r.json()["jwks_uri"]


def _bearer(request: Request) -> Optional[str]:
    h = request.headers.get("authorization", "")
    return h[7:].strip() if h.lower().startswith("bearer ") else None


def current_user(request: Request) -> Principal:
    if settings.AUTH_MODE == "dev":
        return Principal("dev-user", {"*"})
    token = _bearer(request)
    if not token:
        raise HTTPException(401, "bearer token required", headers={"WWW-Authenticate": "Bearer"})
    try:
        key = _jwks_client(_oidc_jwks_url(settings.OIDC_ISSUER)).get_signing_key_from_jwt(token)
        claims = jwt.decode(token, key.key, algorithms=["RS256", "RS384", "ES256", "ES384"],
                            audience=settings.OIDC_AUDIENCE or None, issuer=settings.OIDC_ISSUER,
                            options={"require": ["exp", "iss", "sub"]})
    except Exception as e:  # signature, expiry, audience, network
        log.warning("token rejected: %s", e)
        raise HTTPException(401, "invalid token", headers={"WWW-Authenticate": "Bearer"})
    scopes = set((claims.get("scope") or claims.get("scp") or "").split()) if isinstance(
        claims.get("scope") or claims.get("scp") or "", str) else set(claims.get("scp") or [])
    return Principal(claims.get("fhirUser") or claims["sub"], scopes, claims["iss"])


def require(scope: str):
    def dep(user: Principal = Depends(current_user)) -> Principal:
        if not user.allows(scope):
            raise HTTPException(403, f"scope {scope} required")
        return user
    return dep


def verify_cds_client(request: Request) -> str:
    """Verify the CDS Hooks client JWT; returns the issuer (EHR) identifier."""
    if settings.AUTH_MODE == "dev" and not settings.CDS_TRUSTED_ISSUERS:
        return "dev-ehr"
    token = _bearer(request)
    if not token:
        raise HTTPException(401, "CDS Hooks client JWT required")
    try:
        iss = jwt.decode(token, options={"verify_signature": False}).get("iss", "")
        jwks = settings.CDS_TRUSTED_ISSUERS.get(iss)
        if not jwks:
            raise ValueError(f"untrusted issuer {iss!r}")
        key = _jwks_client(jwks).get_signing_key_from_jwt(token)
        aud = str(request.url).split("?")[0]
        jwt.decode(token, key.key, algorithms=["RS384", "ES384"], audience=aud, issuer=iss,
                   options={"require": ["exp", "iss", "aud", "jti"]})
        return iss
    except Exception as e:
        log.warning("CDS Hooks JWT rejected: %s", e)
        raise HTTPException(401, "invalid CDS Hooks client JWT")
