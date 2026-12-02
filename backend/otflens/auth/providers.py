"""External identity adapters: LDAP (ldap3) and OIDC (authorization code flow with JWKS-verified ID tokens).

Neither adapter invents an identity provider: both are inert unless configured through OTFLENS_LDAP_* / OTFLENS_OIDC_*.
"""

from __future__ import annotations

import secrets
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt

from otflens.auth.security import map_role
from otflens.config import get_settings
from otflens.errors import AuthenticationFailed, ValidationFailed
from otflens.secure import validate_outbound_url


# ----------------------------------------------------------------------------- LDAP
def ldap_enabled() -> bool:
    s = get_settings()
    return bool(s.ldap_server and s.ldap_user_dn_template)


def ldap_authenticate(username: str, password: str, *, server_factory=None) -> dict[str, Any]:
    """Bind as the user (simple bind over TLS by default) and map group membership to a role."""
    from ldap3 import ALL, Connection, Server
    from ldap3.core.exceptions import LDAPException
    from ldap3.utils.conv import escape_filter_chars
    from ldap3.utils.dn import escape_rdn

    s = get_settings()
    if not ldap_enabled():
        raise AuthenticationFailed("LDAP is not configured")
    if not password:
        raise AuthenticationFailed("Invalid username or password")  # an empty password would be an anonymous bind
    template = s.ldap_user_dn_template or ""
    user_dn = template.format(username=escape_rdn(username))
    server = server_factory() if server_factory else Server(s.ldap_server, use_ssl=s.ldap_use_ssl, get_info=ALL, connect_timeout=5)
    try:
        conn = Connection(server, user=user_dn, password=password, raise_exceptions=True,
                          **({"client_strategy": "MOCK_SYNC"} if server_factory else {}))
        if not conn.bind():
            raise AuthenticationFailed("Invalid username or password")
    except LDAPException as exc:
        raise AuthenticationFailed("Invalid username or password") from exc
    try:
        conn.search(user_dn, "(objectClass=*)", attributes=["memberOf", "mail", "displayName", "cn"])
        groups: list[str] = []
        mail = name = None
        if conn.entries:
            e = conn.entries[0]
            groups = [str(g) for g in (e.memberOf.values if "memberOf" in e else [])]
            mail = str(e.mail) if "mail" in e and e.mail else None
            name = str(e.displayName) if "displayName" in e and e.displayName else (str(e.cn) if "cn" in e and e.cn else None)
        _ = escape_filter_chars
    finally:
        conn.unbind()
    role = map_role(groups, s.ldap_group_role_map)
    return {"username": username, "role": role, "email": mail, "display_name": name, "groups": groups}


# ----------------------------------------------------------------------------- OIDC
def oidc_enabled() -> bool:
    s = get_settings()
    return bool(s.oidc_issuer and s.oidc_client_id and s.oidc_redirect_uri)


def _discovery() -> dict[str, Any]:
    s = get_settings()
    issuer = (s.oidc_issuer or "").rstrip("/")
    validate_outbound_url(issuer, purpose="OIDC issuer")
    r = httpx.get(f"{issuer}/.well-known/openid-configuration", timeout=10, follow_redirects=False)
    r.raise_for_status()
    doc = r.json()
    if doc.get("issuer", "").rstrip("/") != issuer:
        raise ValidationFailed("OIDC discovery issuer mismatch")
    for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        validate_outbound_url(doc[key], purpose=f"OIDC {key}")
    return doc


def oidc_authorization_url() -> tuple[str, str, str]:
    """Return (url, state, nonce). The caller stores state/nonce in a short-lived signed cookie."""
    if not oidc_enabled():
        raise AuthenticationFailed("OIDC is not configured")
    s = get_settings()
    doc = _discovery()
    state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    q = urlencode({"response_type": "code", "client_id": s.oidc_client_id, "redirect_uri": s.oidc_redirect_uri, "scope": "openid profile email",
                   "state": state, "nonce": nonce})
    return f"{doc['authorization_endpoint']}?{q}", state, nonce


def oidc_complete(code: str, state: str, expected_state: str, nonce: str, *, jwks_client=None) -> dict[str, Any]:
    s = get_settings()
    if not secrets.compare_digest(state, expected_state):
        raise AuthenticationFailed("OIDC state mismatch")
    doc = _discovery()
    data = {"grant_type": "authorization_code", "code": code, "redirect_uri": s.oidc_redirect_uri, "client_id": s.oidc_client_id}
    if s.oidc_client_secret:
        data["client_secret"] = s.oidc_client_secret
    r = httpx.post(doc["token_endpoint"], data=data, timeout=10, follow_redirects=False)
    if r.status_code != 200:
        raise AuthenticationFailed("OIDC token exchange failed")
    id_token = r.json().get("id_token")
    if not id_token:
        raise AuthenticationFailed("OIDC provider returned no id_token")
    client = jwks_client or jwt.PyJWKClient(doc["jwks_uri"])
    key = client.get_signing_key_from_jwt(id_token).key
    try:
        claims = jwt.decode(id_token, key, algorithms=["RS256", "ES256"], audience=s.oidc_client_id, issuer=doc["issuer"],
                            options={"require": ["exp", "iss", "aud", "sub"]})
    except jwt.PyJWTError as exc:
        raise AuthenticationFailed("OIDC id_token validation failed") from exc
    if claims.get("nonce") != nonce:
        raise AuthenticationFailed("OIDC nonce mismatch")
    role = map_role(claims.get(s.oidc_role_claim))
    username = claims.get("preferred_username") or claims.get("email") or claims["sub"]
    return {"username": username, "role": role, "email": claims.get("email"), "display_name": claims.get("name")}
