#!/usr/bin/env bash
# 是否已有该发行版的 PPA 索引；仅明确的 404 表示首次发布前的空仓库。
set -euo pipefail
OWNER="${1:?}"
PPA="${2:?}"
SERIES="${3:?}"

# curl truncates the output file before retrying responses with a body.
RESPONSE_FILE="$(mktemp)"
trap 'rm -f -- "$RESPONSE_FILE"' EXIT

STATUS="$(curl -sSL --connect-timeout 15 --max-time 60 --retry 3 --retry-delay 1 \
  --output "$RESPONSE_FILE" --write-out '%{http_code}' \
  "https://ppa.launchpadcontent.net/${OWNER}/${PPA}/ubuntu/dists/${SERIES}/Release")" || {
  CURL_EXIT_CODE=$?
  echo "::error title=Launchpad PPA index check failed::Cannot check ppa:${OWNER}/${PPA} ${SERIES} Release index (curl exit code ${CURL_EXIT_CODE})." >&2
  exit "$CURL_EXIT_CODE"
}
case "$STATUS" in
  200) echo true ;;
  404)
    echo "::notice::PPA has no ${SERIES} index yet; using Ubuntu and local upstream debs only." >&2
    echo false
    ;;
  *)
    echo "::error title=Launchpad PPA index check failed::Cannot check ppa:${OWNER}/${PPA} ${SERIES} Release index (HTTP ${STATUS}); refusing to assume an empty repository." >&2
    exit 1
    ;;
esac
