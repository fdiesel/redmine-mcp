# Redmine MCP

A small layer on top of [jztan/redmine-mcp-server](https://github.com/jztan/redmine-mcp-server)
that makes it cheap and hard to misuse, also for smaller models. The server
itself is an ordinary pinned dependency, not a copy: up to v0.12.0 this
repository was a fork of it.

## What the layer does

- Offers 16 tools instead of 52, with short descriptions that already name this
  Redmine's statuses (open and closed), trackers, priorities and activities.
- Accepts names wherever Redmine wants ids, and the usual misspellings of a
  call (`status`, `status_id`, `status_name`, filters nested in `filters`).
- Refuses what it cannot resolve and lists the valid values. Nothing is ignored
  silently.
- Returns `status` and `is_closed` on every issue, says when closed issues are
  hidden, and reports a status change that the workflow refused.
- Books and corrects time, including custom fields such as a start and end time,
  which it takes by name and shows on every entry.
- Reports custom fields that Redmine dropped, on issues and on time entries.

## Configuration

| Variable | Meaning |
|---|---|
| `REDMINE_URL` | Base URL of Redmine |
| `REDMINE_API_KEY`, or `REDMINE_USERNAME` and `REDMINE_PASSWORD` | The account the server uses |
| `REDMINE_ME_USER_ID` | With a shared account: the id of the person "me" stands for. Time is booked for this person, which needs the permission "Log spent time for other users". |
| `REDMINE_TEXT_FORMATTING` | `common_mark`, `markdown` or `textile`, as set in Redmine |
| `PUBLIC_HOST`, `PUBLIC_PORT`, `PUBLIC_SCHEME` | Address used in attachment links |
| `REDMINE_MCP_ALLOW_TOOLS` | Replaces the default selection of 16 tools |

All other variables of the
[server](https://github.com/jztan/redmine-mcp-server#environment-variables-configuration)
work too.

## Login

`/mcp` is only open to people who signed in at an OpenID Connect provider such as
[Pocket ID](https://pocket-id.org). The provider decides who gets in; every
request then runs with the server's own Redmine account. MCP clients register
themselves with this server, so the provider needs just one client.

| Variable | Meaning |
|---|---|
| `REDMINE_MCP_BASE_URL` | Public address of this server without `/mcp` |
| `OIDC_ISSUER` | Address of the provider |
| `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET` | The client created there |
| `REDMINE_MCP_JWT_SIGNING_KEY` | Long random value, `openssl rand -hex 32`. Changing it signs everyone out. |
| `OIDC_SIGNING_ALG` | Signature the provider uses for this client, default `RS256` |
| `REDMINE_MCP_ALLOWED_CLIENT_REDIRECT_URIS` | Default: the Claude apps and clients on the own computer |
| `REDMINE_MCP_WITHOUT_LOGIN` | `true` turns the login off. Whoever reaches `/mcp` then acts as the Redmine account. |

In Pocket ID: create a client with the callback
`https://<this server>/auth/callback`, turn on PKCE, and restrict it to a user
group. Without the restriction everyone with an account there gets in.

In Claude: add a custom connector with `https://<this server>/mcp` and leave the
client ID empty. The server must answer at the root of its host name, because
clients also read `/.well-known/...`, `/register`, `/authorize`, `/token`,
`/consent` and `/auth/callback`.

Someone removed from the group is out at the next refresh, at most one access
token lifetime later (set in the Pocket ID client, 60 minutes by default). Keep
the volume at `/app/data`: it holds the logins, encrypted.

`/health` answers without a login. So do the short-lived attachment links, whose
addresses cannot be guessed.

## Redmine settings that lose data silently

- **Time entry custom fields:** Redmine drops every custom field that the role of the booking account cannot see, including its default value and even if the field is required. Redmine reports no error. The server names the fields as unknown or `not_applied`. If you use such fields, make them visible to the role of the server's account (Administration, Custom fields, Spent time).
- **Editing time entries:** before Redmine 6.1.6 ([#44610](https://www.redmine.org/issues/44610)), an edit by an account that cannot see such a field deletes the stored value. Do not give the role "Edit time logs" on an older version unless it can see all of these fields.
- **Tracker fields:** a standard field that is switched off in the tracker, such as description or priority, is not stored. The server reports it as `not_applied`.

## Run

```bash
cp .env.example .env
docker compose up -d --build
```

The endpoint is `http://127.0.0.1:8000/mcp`, health is at `/health`.

## Test

```bash
pip install -e ".[test]" -c constraints.txt
tests/run.sh
```

This starts a throwaway Redmine in Docker, calls every offered tool against it,
and signs in against a stand-in OpenID provider. `REDMINE_VERSION=5.1 tests/run.sh` picks another version. Verified with 5.1,
6.1 and 7.0.

## Update the server

Change the version in `pyproject.toml` and `constraints.txt`, then run the tests.
The layer relies on the server's answers, so do not skip them.
