"""Starts the server behind a login at an OpenID Connect provider.

The server itself only knows logins that go through Redmine. Here the provider
(Pocket ID, for example) decides who may use the server at all, and every
request then runs with the server's own Redmine account.

MCP clients register themselves with this server. The provider only ever sees
one client, so it does not have to support dynamic client registration.
"""

import logging
import os

import uvicorn
from fastmcp.server.auth.oauth_proxy.upstream import OAuthError
from fastmcp.server.auth.oidc_proxy import OIDCProxy
from mcp.server.auth.provider import TokenError
from redmine_mcp_server import _client, main as server
from redmine_mcp_server._env import get_required, get_required_secret

logger = logging.getLogger(__name__)

CLAUDE_REDIRECT_URIS = (
    "https://claude.ai/api/mcp/auth_callback",
    "http://localhost:*",
    "http://127.0.0.1:*",
)


class Login(OIDCProxy):
    async def exchange_refresh_token(self, *args, **kwargs):
        try:
            return await super().exchange_refresh_token(*args, **kwargs)
        except OAuthError as error:
            # The answer for a user who lost access. As anything but
            # invalid_grant the client would retry instead of signing in again.
            if error.error == "access_denied":
                raise TokenError("invalid_grant", "Access was withdrawn") from error
            raise


def build_login() -> Login:
    issuer = get_required("OIDC_ISSUER").rstrip("/")
    redirect_uris = os.getenv("REDMINE_MCP_ALLOWED_CLIENT_REDIRECT_URIS", "")
    return Login(
        config_url=f"{issuer}/.well-known/openid-configuration",
        client_id=get_required("OIDC_CLIENT_ID"),
        client_secret=get_required_secret("OIDC_CLIENT_SECRET"),
        base_url=get_required("REDMINE_MCP_BASE_URL").rstrip("/"),
        jwt_signing_key=get_required_secret("REDMINE_MCP_JWT_SIGNING_KEY"),
        algorithm=os.getenv("OIDC_SIGNING_ALG") or "RS256",
        # offline_access gets the refresh token that keeps clients signed in.
        required_scopes=["openid", "offline_access"],
        allowed_client_redirect_uris=redirect_uris.replace(",", " ").split()
        or list(CLAUDE_REDIRECT_URIS),
        # Providers reject a resource they do not know, and this server's
        # address is only known to its own clients.
        forward_resource=False,
    )


def build_app():
    if os.getenv("REDMINE_MCP_WITHOUT_LOGIN", "").lower() == "true":
        logger.warning("No login: whoever reaches /mcp acts as the Redmine account.")
        return server.app
    if server.REDMINE_AUTH_MODE != "legacy":
        return server.app
    login = build_login()
    # The server would send the caller's token to Redmine as if Redmine had
    # issued it. Redmine does not know it and answers as to a stranger.
    _client.get_access_token = lambda: None
    server.mcp.auth = login
    return server.build_authenticated_app(server.mcp, login)


def main():
    if server.get_transport() == "stdio":
        server.run_stdio()
        return
    uvicorn.run(
        build_app(),
        host=os.getenv("SERVER_HOST", "127.0.0.1"),
        port=int(os.getenv("SERVER_PORT", "8000")),
        log_config=None,
    )
