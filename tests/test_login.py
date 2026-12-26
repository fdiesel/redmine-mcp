"""The login in front of the server, against a stand-in OpenID provider."""

import base64
import hashlib
import os
import re
import secrets
import socket
import threading
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import uvicorn
from fastmcp.server.auth.providers.jwt import RSAKeyPair
from starlette.applications import Starlette
from starlette.responses import JSONResponse, RedirectResponse
from starlette.routing import Route

CLAUDE = "https://claude.ai/api/mcp/auth_callback"
PROXYLESS = {"trust_env": False, "timeout": 15}


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def serve(app, port):
    server = uvicorn.Server(uvicorn.Config(app, port=port, log_config=None))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    return server


class Provider:
    """Like Pocket ID: one known client, refuses a resource it does not know."""

    def __init__(self, port):
        self.url = f"http://localhost:{port}"
        self.keys = RSAKeyPair.generate()
        self.may_enter = True
        self.asked = {}
        self.app = Starlette(
            routes=[
                Route("/.well-known/openid-configuration", self.discovery),
                Route("/jwks", self.jwks),
                Route("/authorize", self.authorize),
                Route("/token", self.token, methods=["POST"]),
            ]
        )

    async def discovery(self, request):
        return JSONResponse(
            {
                "issuer": self.url,
                "authorization_endpoint": f"{self.url}/authorize",
                "token_endpoint": f"{self.url}/token",
                "jwks_uri": f"{self.url}/jwks",
                "response_types_supported": ["code"],
                "subject_types_supported": ["public"],
                "id_token_signing_alg_values_supported": ["RS256"],
            }
        )

    async def jwks(self, request):
        from cryptography.hazmat.primitives.serialization import load_pem_public_key

        numbers = load_pem_public_key(self.keys.public_key.encode()).public_numbers()

        def encode(value):
            raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
            return base64.urlsafe_b64encode(raw).decode().rstrip("=")

        key = {"kty": "RSA", "alg": "RS256", "use": "sig", "kid": "k"}
        return JSONResponse(
            {"keys": [{**key, "n": encode(numbers.n), "e": encode(numbers.e)}]}
        )

    async def authorize(self, request):
        self.asked = dict(request.query_params)
        if "resource" in self.asked:
            answer = "error=invalid_target"
        else:
            answer = "code=c0de"
        return RedirectResponse(
            f"{self.asked['redirect_uri']}?{answer}&state={self.asked['state']}"
        )

    async def token(self, request):
        if not self.may_enter:
            return JSONResponse({"error": "access_denied"}, 403)
        token = self.keys.create_token(
            subject="someone",
            issuer=self.url,
            audience="redmine-mcp",
            scopes=["openid", "offline_access"],
            kid="k",
        )
        return JSONResponse(
            {
                "access_token": token,
                "token_type": "Bearer",
                "expires_in": 3600,
                "refresh_token": secrets.token_urlsafe(),
                "scope": "openid offline_access",
            }
        )


@pytest.fixture
def site(monkeypatch, tmp_path):
    from fastmcp import settings

    from redmine_mcp_compact import serve as entry

    provider = Provider(free_port())
    port = free_port()
    monkeypatch.setattr(settings, "home", tmp_path)
    monkeypatch.setenv("OIDC_ISSUER", provider.url)
    monkeypatch.setenv("OIDC_CLIENT_ID", "redmine-mcp")
    monkeypatch.setenv("OIDC_CLIENT_SECRET", "provider-secret")
    monkeypatch.setenv("REDMINE_MCP_BASE_URL", f"http://localhost:{port}")
    monkeypatch.setenv("REDMINE_MCP_JWT_SIGNING_KEY", "k" * 40)
    monkeypatch.setattr(entry.server.mcp, "auth", None)
    servers = [serve(provider.app, urlsplit(provider.url).port)]
    servers.append(serve(entry.build_app(), port))
    with httpx.Client(base_url=f"http://localhost:{port}", **PROXYLESS) as client:
        yield client, provider
    for server in servers:
        server.should_exit = True


def ask(client, token=None, method="tools/list", **params):
    headers = {"accept": "application/json, text/event-stream"}
    if token:
        headers["authorization"] = f"Bearer {token}"
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    return client.post("/mcp", headers=headers, json=body)


def register(client, redirect_uri=CLAUDE):
    return client.post(
        "/register",
        json={
            "client_name": "Claude",
            "redirect_uris": [redirect_uri],
            "token_endpoint_auth_method": "none",
        },
    )


def sign_in(client):
    client_id = register(client).json()["client_id"]
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    page = client.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": CLAUDE,
            "state": "s",
            "scope": "openid offline_access",
            "code_challenge": base64.urlsafe_b64encode(digest).decode().rstrip("="),
            "code_challenge_method": "S256",
            "resource": f"{client.base_url}/mcp".replace("//mcp", "/mcp"),
        },
        follow_redirects=True,
    )
    assert CLAUDE in page.text
    form = dict(re.findall(r'name="(\w+)" value="([^"]*)"', page.text))
    step = client.post(str(page.url), data={**form, "action": "approve"})
    while not step.headers["location"].startswith(CLAUDE):
        step = client.get(step.headers["location"])
    answer = parse_qs(urlsplit(step.headers["location"]).query)
    tokens = client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": answer["code"][0],
            "redirect_uri": CLAUDE,
            "client_id": client_id,
            "code_verifier": verifier,
        },
    )
    assert tokens.status_code == 200, tokens.text
    return {**tokens.json(), "client_id": client_id}


def refresh(client, tokens):
    return client.post(
        "/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
            "client_id": tokens["client_id"],
        },
    )


def test_without_login_nothing_answers_but_the_way_to_it(site):
    client, provider = site
    for token in (None, "made-up", provider.keys.create_token(issuer=provider.url)):
        assert ask(client, token).status_code == 401
    pointer = ask(client).headers["www-authenticate"]
    metadata = client.get(re.search(r'resource_metadata="([^"]+)"', pointer)[1]).json()
    assert metadata["resource"] == f"{client.base_url}".rstrip("/") + "/mcp"


def test_only_claude_and_local_clients_can_register(site):
    client, _ = site
    assert register(client).status_code == 201
    assert register(client, "http://localhost:3118/callback").status_code == 201
    assert register(client, "https://evil.example.com/cb").status_code == 400


def test_sign_in_use_and_refresh(site):
    client, provider = site
    tokens = sign_in(client)
    assert provider.asked["client_id"] == "redmine-mcp"
    answer = ask(client, tokens["access_token"])
    assert answer.status_code == 200 and "list_redmine_issues" in answer.text
    renewed = refresh(client, tokens)
    assert renewed.status_code == 200
    assert ask(client, renewed.json()["access_token"]).status_code == 200


@pytest.mark.skipif("DEV_KEY" not in os.environ, reason="needs tests/run.sh")
def test_signed_in_calls_use_the_redmine_account(site):
    """And not the provider's token, which Redmine would treat as anonymous."""
    client, _ = site
    token = sign_in(client)["access_token"]
    answer = ask(
        client,
        token,
        "tools/call",
        name="list_redmine_issues",
        arguments={"project_id": "demo", "status": "closed", "limit": 1},
    )
    assert '\\"is_closed\\":true' in answer.text, answer.text


def test_withdrawn_access_ends_at_the_next_refresh(site):
    client, provider = site
    tokens = sign_in(client)
    provider.may_enter = False
    answer = refresh(client, tokens)
    assert answer.status_code in (400, 401)
    assert answer.json()["error"] == "invalid_grant"


def test_does_not_start_open_by_accident(monkeypatch):
    from redmine_mcp_compact import serve as entry

    for name in ("OIDC_ISSUER", "REDMINE_MCP_WITHOUT_LOGIN"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(RuntimeError, match="OIDC_ISSUER"):
        entry.build_app()
    monkeypatch.setenv("REDMINE_MCP_WITHOUT_LOGIN", "true")
    assert entry.build_app() is entry.server.app
