#!/usr/bin/env python3
"""Translate the runner's Ubuntu deb822 URIs/suites/components to pbuilder config.

Ubuntu archive authentication still uses pbuilder's Ubuntu archive keyring.
No mirror fallback: missing or ambiguous target pockets must stop the build.
"""
from pathlib import Path
import os
import shlex
import sys
from urllib.parse import unquote, urlsplit


def mirrors(path, series):
    stanzas = []
    fields = {}
    key = None
    for line in Path(path).read_text().splitlines() + ['']:
        if line.lstrip().startswith('#'):
            continue
        if not line.strip():
            if fields:
                stanzas.append(fields)
            fields, key = {}, None
        elif line[0].isspace() and key:
            fields[key] += ' ' + line.strip()
        else:
            key, value = line.split(':', 1)
            key = key.lower()
            fields[key] = value.strip()

    pockets = {}
    for stanza in stanzas:
        if stanza.get('enabled', 'yes').lower() == 'no':
            continue
        if 'deb' not in stanza.get('types', '').split():
            continue
        for suite in stanza.get('suites', '').split():
            if suite != series and not suite.startswith(series + '-'):
                continue
            uris = stanza.get('uris', '').split()
            components = stanza.get('components', '').split()
            if len(uris) != 1 or not components:
                raise ValueError(f'{suite}: expected one URI and nonempty Components')
            entry = (uris[0], ' '.join(components))
            if suite in pockets and pockets[suite] != entry:
                raise ValueError(f'{suite}: conflicting Ubuntu source entries')
            pockets[suite] = entry

    required = (series, series + '-updates', series + '-security')
    for suite in required:
        if suite not in pockets:
            raise ValueError(f'{path}: missing enabled deb source for {suite}')
    bindmounts = []
    bootstrap_mirrors = {}
    for mirror, _ in pockets.values():
        if not mirror.startswith('mirror+file:'):
            continue
        location = urlsplit(mirror.removeprefix('mirror+'))
        filename = unquote(location.path)
        # pbuilder splits BINDMOUNTS on whitespace and uses ':' for remapping.
        if (location.netloc or location.query or location.fragment or
                not Path(filename).is_absolute() or
                any(c.isspace() or c == ':' for c in filename)):
            raise ValueError(f'{mirror}: unsupported local mirror list path')
        # debootstrap cannot use APT's mirror+file transport. Bootstrap from
        # the first HTTP(S) entry; APT keeps the original list and its ordering.
        candidates = [line.split()[0] for line in Path(filename).read_text().splitlines()
                      if line.strip() and not line.lstrip().startswith('#')]
        candidates = [entry for entry in candidates
                      if urlsplit(entry).scheme in ('http', 'https') and urlsplit(entry).netloc]
        if not candidates:
            raise ValueError(f'{filename}: no HTTP(S) mirror for debootstrap')
        bootstrap_mirrors[mirror] = candidates[0]
        if filename not in bindmounts:
            bindmounts.append(filename)
    uri, components = pockets[series]
    return {
        'MIRRORSITE': uri,
        'UBUNTU_BOOTSTRAP_MIRROR': bootstrap_mirrors.get(uri, uri),
        'COMPONENTS': components,
        'UBUNTU_MIRROR_BINDMOUNTS': ' '.join(bindmounts),
        'UBUNTU_OTHER_MIRRORS': ' | '.join(
            f'deb {pockets[suite][0]} {suite} {pockets[suite][1]}'
            for suite in pockets if suite != series),
    }


if __name__ == '__main__':
    try:
        config = mirrors(sys.argv[2] if len(sys.argv) > 2 else
                         os.environ.get('UBUNTU_SOURCES',
                                        '/etc/apt/ppa-sources.list.d/ubuntu.sources'),
                         sys.argv[1])
    except (OSError, ValueError) as error:
        sys.exit(str(error))
    for name, value in config.items():
        print(f'{name}={shlex.quote(value)}')
