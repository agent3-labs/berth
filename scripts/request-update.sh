#!/bin/sh
# Asks a Berth server to update itself, and waits until it has.
#
# The pipeline runs this after a merge to the branch the server follows. It can
# be run by hand too.
#
# Usage: request-update.sh [commit the server should end up on]
#
# Reads from the environment:
#   BERTH_UPDATE_URL    the update hook's URL
#   BERTH_UPDATE_TOKEN  its token
# `berth hook update` on the server prints both.
set -eu

: "${BERTH_UPDATE_URL:?BERTH_UPDATE_URL is not set. Run 'berth hook update' on the server for it}"
: "${BERTH_UPDATE_TOKEN:?BERTH_UPDATE_TOKEN is not set. Run 'berth hook update' on the server for it}"
expected_commit="${1:-}"

WAIT_SECONDS=600
POLL_INTERVAL_SECONDS=5

answer="$(curl -sS --max-time 60 -X POST \
  -H "Authorization: Bearer $BERTH_UPDATE_TOKEN" -w '\n%{http_code}' "$BERTH_UPDATE_URL")"
status="$(printf '%s' "$answer" | tail -n1)"
printf '%s\n' "$answer" | sed '$d'
if [ "$status" != "202" ]; then
  echo "The server did not start an update (HTTP $status)."
  exit 1
fi

waited_seconds=0
while [ "$waited_seconds" -lt "$WAIT_SECONDS" ]; do
  sleep "$POLL_INTERVAL_SECONDS"
  waited_seconds=$((waited_seconds + POLL_INTERVAL_SECONDS))
  # The update restarts the hook server, so a failed request here is expected once and is retried.
  report="$(curl -sS --max-time 20 -H "Authorization: Bearer $BERTH_UPDATE_TOKEN" "$BERTH_UPDATE_URL" 2>/dev/null)" || continue
  state="$(printf '%s\n' "$report" | sed -n 's/^state: //p' | head -n1)"
  case "$state" in
    done)
      printf '%s\n' "$report"
      commit="$(printf '%s\n' "$report" | sed -n 's/^commit: //p' | head -n1)"
      if [ -n "$expected_commit" ] && [ "$commit" != "$expected_commit" ]; then
        echo "The server updated, but to $commit and not to $expected_commit."
        echo "Check which branch its checkout is on."
        exit 1
      fi
      exit 0
      ;;
    failed)
      printf '%s\n' "$report"
      echo "The update failed on the server."
      exit 1
      ;;
  esac
done

echo "The server did not finish updating within $WAIT_SECONDS seconds."
exit 1
