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
- Books and corrects time.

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

**The default mode has no login.** Whoever can reach `/mcp` acts with the
server's Redmine account, so do not expose it without protection in front.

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

This starts a throwaway Redmine in Docker and calls every offered tool against
it. `REDMINE_VERSION=5.1 tests/run.sh` picks another version. Verified with 5.1,
6.1 and 7.0.

## Update the server

Change the version in `pyproject.toml` and `constraints.txt`, then run the tests.
The layer relies on the server's answers, so do not skip them.
