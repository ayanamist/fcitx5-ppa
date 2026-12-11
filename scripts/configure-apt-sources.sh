#!/usr/bin/env bash
# Limit the disposable runner's host APT to Ubuntu and our Debian source entry.
# Preserve the image's Ubuntu mirrors, suites and signature configuration.
#
# Workaround for https://github.com/actions/runner-images/issues/15501
# (hit in https://github.com/ayanamist/fcitx5-ppa/actions/runs/48658978949 on
# AWS ubuntu-26.04 image 20261207.23.1): cloud-init may leave ubuntu.sources
# as a 0-byte file while the rendered cloud-init template and apt-mirrors.txt
# remain intact. Recover only when ubuntu.sources exists and is empty; still
# fail if the file is missing or neither recovery source is usable.
set -euo pipefail
APT_DIR="${1:-/etc/apt}"
SOURCES_FILE="$APT_DIR/sources.list.d/ubuntu.sources"
CLOUD_TEMPLATE="${CLOUD_APT_TEMPLATE:-/etc/cloud/templates/sources.list.ubuntu.deb822.tmpl}"
OS_RELEASE_FILE="${OS_RELEASE_FILE:-/etc/os-release}"
UBUNTU_KEYRING="${UBUNTU_KEYRING:-/usr/share/keyrings/ubuntu-archive-keyring.gpg}"

recover_empty_ubuntu_sources() {
  local dest="$1"
  # Runner image builds copy the rendered ubuntu.sources into the cloud-init
  # deb822 template; skip it if it contains unexpanded placeholders or points
  # at a missing/empty mirror+file list.
  if [[ -s "$CLOUD_TEMPLATE" ]] && ! grep -q '\$' "$CLOUD_TEMPLATE"; then
    local template_mirrors
    template_mirrors="$(awk '/^[[:space:]]*[Uu][Rr][Ii][Ss]:/ { sub(/^[[:space:]]*[Uu][Rr][Ii][Ss]:[[:space:]]*/, ""); print }' "$CLOUD_TEMPLATE" | grep -oE 'mirror\+file:[^[:space:]]+' || true)"
    local template_usable=true
    if [[ -n "$template_mirrors" ]]; then
      while IFS= read -r mirror_uri; do
        local mirror_path="${mirror_uri#mirror+file:}"
        if [[ ! -s "$mirror_path" ]]; then
          template_usable=false
          break
        fi
      done <<< "$template_mirrors"
    fi
    if [[ "$template_usable" == "true" ]]; then
      echo "::warning::${SOURCES_FILE} is empty; restoring from ${CLOUD_TEMPLATE}" >&2
      cp "$CLOUD_TEMPLATE" "$dest"
      return 0
    fi
  fi

  # Fall back to synthesizing deb822 stanzas from the runner's apt-mirrors.txt
  # so host APT and ubuntu-pbuilder-mirrors.py keep using the cloud mirrors.
  local mirrors_file="$APT_DIR/apt-mirrors.txt"
  if [[ ! -s "$mirrors_file" ]]; then
    echo "::error::${SOURCES_FILE} is empty and neither ${CLOUD_TEMPLATE} nor ${mirrors_file} can restore it" >&2
    return 1
  fi

  local codename=""
  if [[ -r "$OS_RELEASE_FILE" ]]; then
    codename="$(awk -F= '$1 == "VERSION_CODENAME" { gsub(/"/, "", $2); print $2; exit }' "$OS_RELEASE_FILE")"
  fi
  if [[ -z "$codename" ]]; then
    echo "::error::Cannot determine VERSION_CODENAME from ${OS_RELEASE_FILE} to restore ${SOURCES_FILE}" >&2
    return 1
  fi
  if [[ ! -s "$UBUNTU_KEYRING" ]]; then
    echo "::error::Ubuntu archive keyring missing at ${UBUNTU_KEYRING}" >&2
    return 1
  fi

  echo "::warning::${SOURCES_FILE} is empty; synthesizing deb822 sources from ${mirrors_file} (${codename})" >&2
  cat > "$dest" <<EOF
Types: deb
URIs: mirror+file:${mirrors_file}
Suites: ${codename} ${codename}-updates ${codename}-backports
Components: main universe restricted multiverse
Signed-By: ${UBUNTU_KEYRING}

Types: deb
URIs: mirror+file:${mirrors_file}
Suites: ${codename}-security
Components: main universe restricted multiverse
Signed-By: ${UBUNTU_KEYRING}
EOF
}

if [[ ! -f "$SOURCES_FILE" ]]; then
  echo "::error::Missing Ubuntu APT source file: ${SOURCES_FILE}" >&2
  exit 1
fi

install -d "$APT_DIR/ppa-sources.list.d"
DEST="$APT_DIR/ppa-sources.list.d/ubuntu.sources"
if [[ -s "$SOURCES_FILE" ]]; then
  cp "$SOURCES_FILE" "$DEST"
else
  recover_empty_ubuntu_sources "$DEST"
fi

cat > "$APT_DIR/apt.conf.d/99-ppa-sources" <<'EOF'
Dir::Etc::sourcelist "/dev/null";
Dir::Etc::sourceparts "ppa-sources.list.d";
EOF
