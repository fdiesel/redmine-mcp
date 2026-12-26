#!/usr/bin/env bash
# Starts a throwaway Redmine, fills it, and runs all tests against it.
set -euo pipefail
cd "$(dirname "$0")/.."
port="${REDMINE_TEST_PORT:-3999}"
name="redmine-mcp-test-$port"
docker run -d --rm --name "$name" -p "127.0.0.1:$port:3000" "redmine:${REDMINE_VERSION:-6.1}" >/dev/null
trap 'docker stop "$name" >/dev/null' EXIT
for _ in $(seq 60); do curl -sf -o /dev/null "http://127.0.0.1:$port" && break; sleep 2; done
docker cp -q tests/seed.rb "$name:/tmp/seed.rb"
keys="$(docker exec "$name" bundle exec rails runner -e production /tmp/seed.rb 2>/dev/null | grep '^DEV_KEY=')"
export ${keys?}
export REDMINE_URL="http://127.0.0.1:$port" REDMINE_API_KEY="$DEV_KEY"
export REDMINE_MCP_EXTENSIONS=redmine_mcp_compact REDMINE_TEXT_FORMATTING=common_mark
export ATTACHMENTS_DIR="$(mktemp -d)"
"${PYTHON:-python}" -m pytest "$@"
