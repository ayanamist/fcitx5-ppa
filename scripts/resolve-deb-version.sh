#!/usr/bin/env bash
# 查询 Debian sid 源码包版本 (及可选的 PPA 目标版本), 输出到 GITHUB_OUTPUT
# 参数: <package>
set -euo pipefail

PKG="$1"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# showsrc 返回所有版本, 第一条不一定最新. 必须与 apt-get source 默认
# 选择最新版的行为一致, 否则旧 cache key 命中后不会保存本次新编的 deb.
# 完整消费输出, 避免提前退出在 pipefail 下导致 apt-cache SIGPIPE.
VERSIONS="$(apt-cache --only-source showsrc "$PKG" | awk '/^Version:/{print $2}' | sort -u)"
VER=""
while IFS= read -r candidate; do
  [[ -n "$candidate" ]] || continue
  if [[ -z "$VER" ]] || dpkg --compare-versions "$candidate" gt "$VER"; then
    VER="$candidate"
  fi
done <<< "$VERSIONS"
if [[ -z "$VER" ]]; then
  echo "::error::cannot resolve deb version for ${PKG}"
  exit 1
fi

echo "deb_version=${VER}"
if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
  echo "deb_version=${VER}" >> "$GITHUB_OUTPUT"
fi

if [[ -n "${OWNER:-}" && -n "${PPA:-}" && -n "${SERIES:-}" ]]; then
  HISTORY="$(python3 "${SCRIPT_DIR}/ppa-state.py" "$OWNER" "$PPA" "$PKG" "$SERIES" "$VER")"
  PPA_STATE="$(jq -r '.state' <<< "$HISTORY")"
  TARGET_VERSION="$(jq -r '.target_version // empty' <<< "$HISTORY")"
  if [[ "$PPA_STATE" == "unknown" || -z "$TARGET_VERSION" ]]; then
    echo "::error::PPA state is unknown for ${PKG} ${VER}; refusing to resolve cache version."
    exit 1
  fi
  if [[ -n "${PPA_STATE_FILE:-}" ]]; then
    mkdir -p "$(dirname "$PPA_STATE_FILE")"
    jq -n --arg deb_version "$VER" --argjson history "$HISTORY" \
      '{deb_version: $deb_version, history: $history}' > "$PPA_STATE_FILE"
  fi
  echo "ppa_version=${TARGET_VERSION}"
  if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
    echo "ppa_version=${TARGET_VERSION}" >> "$GITHUB_OUTPUT"
  fi
fi
