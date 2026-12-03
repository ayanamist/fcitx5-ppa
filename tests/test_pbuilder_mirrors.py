"""Runner Ubuntu source reuse (2026-12-03, Noble/Resolute, APT mirror+file).

Exercise deb822 translation and the actual update command, including cached base
replacement, PPA absence and local repos. Creation is covered by test_ppa_series.
Run: bash scripts/test.sh. These tests do not bootstrap a privileged chroot.
Run 47046485410 on 859dd9f failed because /etc/apt/apt-mirrors.txt was absent
inside cached chroots. File mounts must survive alongside PPA keys/local repos;
fresh debootstrap uses the first HTTP(S) list entry, APT retains the original URI.
Evidence: https://github.com/ayanamist/fcitx5-ppa/actions/runs/47046485410
pbuilder file mounts and additive --bindmounts:
https://salsa.debian.org/pbuilder-team/pbuilder/-/blob/master/pbuilder-modules
https://salsa.debian.org/pbuilder-team/pbuilder/-/blob/master/pbuilder-checkparams
debootstrap download transports:
https://salsa.debian.org/installer-team/debootstrap/-/blob/master/functions
pbuilder update requires --override-config to replace cached sources:
https://manpages.ubuntu.com/manpages/noble/man8/pbuilder.8.html
"""
import importlib.util
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/ubuntu-pbuilder-mirrors.py'
SPEC = importlib.util.spec_from_file_location('ubuntu_mirrors', SCRIPT)
MIRRORS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MIRRORS)


def sources(series):
    return (
        '# Runner archive and security may use different mirrors.\n'
        'Types: deb deb-src\nURIs: https://runner.example/ubuntu/\n'
        f'Suites: {series} {series}-updates\n {series}-backports\n'
        'Components: main restricted\n universe multiverse\n'
        'Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n\n'
        'Types: deb\nURIs: https://security.example/ubuntu/\n'
        f'Suites: {series}-security\nComponents: main universe\n\n'
        'Enabled: no\nTypes: deb\nURIs: https://disabled.example/ubuntu/\n'
        f'Suites: {series}\nComponents: main\n\n'
        'Types: deb-src\nURIs: https://source-only.example/ubuntu/\n'
        f'Suites: {series}\nComponents: main\n')


class PbuilderMirrorsTest(unittest.TestCase):
    def test_file_mirror_lists_are_mounted_for_fresh_and_cached_chroots(self):
        action = yaml.safe_load((ROOT / '.github/actions/setup-ppa-env/action.yml').read_text())
        command = next(s['run'] for s in action['runs']['steps']
                       if s.get('name') == 'Create pbuilder chroot if missing')
        for series in ('noble', 'resolute'):
            for signed in (False, True):
                for cached in (False, True):
                    with self.subTest(series=series, signed=signed, cached=cached), \
                            tempfile.TemporaryDirectory() as directory:
                        root = Path(directory)
                        archive, security = root / 'archive.txt', root / 'security.txt'
                        archive.write_text('# ordered runner mirrors\n'
                                           'https://runner.example/ubuntu/\tarch:amd64\n'
                                           'http://fallback.example/ubuntu/\n')
                        security.write_text('https://security.example/ubuntu/\n')
                        fixture = root / 'ubuntu.sources'
                        fixture.write_text(sources(series).replace(
                            'https://runner.example/ubuntu/', f'mirror+file:{archive}').replace(
                            'https://security.example/ubuntu/', f'mirror+file:{security}'))
                        capture = root / 'pbuilderrc'
                        # Execute the production action body with isolated cache/base paths.
                        body = command.replace('CACHE_DIR="$HOME/pbuilder-cache"',
                                               f'CACHE_DIR={shlex.quote(str(root / "cache"))}')
                        body = body.replace('BASE="/var/cache/pbuilder/base-${SERIES}.tgz"',
                                            f'BASE={shlex.quote(str(root / "base.tgz"))}')
                        if cached:
                            (root / 'base.tgz').touch()
                        sudo = root / 'sudo'
                        sudo.write_text('#!/bin/sh\n'
                                        'case "$1" in\n'
                                        'tee) cat > "$CAPTURE";;\n'
                                        'pbuilder) printf "%s\\n" "$@" > "$CREATED";;\n'
                                        'esac\n')
                        sudo.chmod(0o755)
                        env = dict(os.environ, PATH=f'{root}:{os.environ["PATH"]}',
                                   GITHUB_WORKSPACE=str(ROOT), SERIES=series,
                                   UBUNTU_SOURCES=str(fixture), CAPTURE=str(capture),
                                   CREATED=str(root / 'created'), OWNER='owner', PPA='ppa',
                                   PPA_ALLOW_UNTRUSTED='no' if signed else 'yes',
                                   PPA_KEYRING='/fixture/ppa.gpg', PPA_HAS_SERIES='true')
                        result = subprocess.run(['bash', '-euc', body], env=env,
                                                text=True, capture_output=True)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        config = capture.read_text()
                        mounts = subprocess.run(
                            ['bash', '-euc', config + '\nprintf "%s" "$BINDMOUNTS"'],
                            text=True, capture_output=True)
                        self.assertEqual(mounts.returncode, 0, mounts.stderr)
                        self.assertEqual(mounts.stdout.split(),
                                         [str(archive), str(security)] +
                                         (['/fixture'] if signed else []))
                        self.assertEqual((root / 'created').exists(), not cached)
                        if not cached:
                            args = (root / 'created').read_text().splitlines()
                            self.assertEqual(args[args.index('--mirror') + 1],
                                             'https://runner.example/ubuntu/')
                        self.assertIn(f'MIRRORSITE="mirror+file:{archive}"', config)
                        self.assertIn(f'mirror+file:{security} {series}-security', config)

    def test_missing_file_mirror_list_fails_before_emitting_config(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / 'ubuntu.sources'
            fixture.write_text(sources('noble').replace(
                'https://runner.example/ubuntu/', f'mirror+file:{directory}/missing.txt'))
            result = subprocess.run([sys.executable, str(SCRIPT), 'noble', str(fixture)],
                                    text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, '')
            self.assertIn('missing.txt', result.stderr)

    def test_unusable_file_mirror_lists_fail(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fixture = root / 'ubuntu.sources'
            mirror = root / 'mirrors.txt'
            fixture.write_text(sources('noble').replace(
                'https://runner.example/ubuntu/', f'mirror+file:{mirror}'))
            for content in ('', '# no mirrors\n', 'file:/ubuntu\n'):
                with self.subTest(content=content):
                    mirror.write_text(content)
                    with self.assertRaisesRegex(ValueError, 'no HTTP'):
                        MIRRORS.mirrors(fixture, 'noble')

    def test_runner_mirrors_components_and_pockets_are_preserved(self):
        for series in ('noble', 'resolute'):
            with self.subTest(series=series), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'ubuntu.sources'
                path.write_text(sources(series))
                config = MIRRORS.mirrors(path, series)
                self.assertEqual(config['MIRRORSITE'], 'https://runner.example/ubuntu/')
                self.assertEqual(config['UBUNTU_BOOTSTRAP_MIRROR'], config['MIRRORSITE'])
                self.assertEqual(config['UBUNTU_MIRROR_BINDMOUNTS'], '')
                self.assertEqual(config['COMPONENTS'], 'main restricted universe multiverse')
                self.assertEqual(config['UBUNTU_OTHER_MIRRORS'],
                                 f'deb https://runner.example/ubuntu/ {series}-updates '
                                 'main restricted universe multiverse | '
                                 f'deb https://runner.example/ubuntu/ {series}-backports '
                                 'main restricted universe multiverse | '
                                 f'deb https://security.example/ubuntu/ {series}-security '
                                 'main universe')

    def test_missing_wrong_series_and_ambiguous_sources_fail_without_fallback(self):
        for text in ('', sources('resolute'),
                     sources('noble').replace(' noble-updates', ''),
                     sources('noble').replace('noble-security', 'other-security'),
                     sources('noble').replace('https://runner.example/ubuntu/',
                                             'https://one.example/ https://two.example/'),
                     sources('noble') + '\nTypes: deb\nURIs: https://other.example/\n'
                     'Suites: noble\nComponents: main\n'):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'ubuntu.sources'
                path.write_text(text)
                result = subprocess.run([sys.executable, str(SCRIPT), 'noble', str(path)],
                                        text=True, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, '')

    def test_update_overrides_cached_mirrors_and_preserves_extra_repos(self):
        script = (ROOT / 'scripts/build-and-upload.sh').read_text()
        command = script[script.index('UBUNTU_CONFIG='):script.index('sudo -E pbuilder build')]
        for series in ('noble', 'resolute'):
            for has_ppa in ('true', 'false'):
                for local_repo in (False, True):
                    with self.subTest(series=series, ppa=has_ppa, local=local_repo), \
                            tempfile.TemporaryDirectory() as directory:
                        root = Path(directory)
                        fixture = root / 'ubuntu.sources'
                        fixture.write_text(sources(series))
                        (root / 'Packages').touch()
                        sudo = root / 'sudo'
                        sudo.write_text(f'#!{sys.executable}\nimport json, os, sys\n'
                                        'open(os.environ["CAPTURE"], "w").write(json.dumps(sys.argv[1:]))\n')
                        sudo.chmod(0o755)
                        capture = root / 'args.json'
                        env = dict(os.environ, PATH=f'{root}:{os.environ["PATH"]}',
                                   GITHUB_WORKSPACE=str(ROOT), SERIES=series,
                                   UBUNTU_SOURCES=str(fixture),
                                   OWNER='owner', PPA='ppa', PPA_HAS_SERIES=has_ppa,
                                   PPA_ALLOW_UNTRUSTED='no', PPA_KEYRING='/fixture/ppa.gpg',
                                   PBUILDER_BASE='/fixture/cached-base.tgz',
                                   LOCAL_REPO_DIR=str(root) if local_repo else '',
                                   CAPTURE=str(capture))
                        result = subprocess.run(['bash', '-euc', command], env=env,
                                                text=True, capture_output=True)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        args = json.loads(capture.read_text())
                        self.assertEqual(args[:4], ['-E', 'pbuilder', 'update', '--override-config'])
                        self.assertEqual(args[args.index('--mirror') + 1],
                                         'https://runner.example/ubuntu/')
                        self.assertEqual(args[args.index('--components') + 1],
                                         'main restricted universe multiverse')
                        self.assertEqual(args[args.index('--basetgz') + 1], '/fixture/cached-base.tgz')
                        mirrors = args[args.index('--othermirror') + 1]
                        self.assertIn(f'https://security.example/ubuntu/ {series}-security', mirrors)
                        self.assertEqual('ppa.launchpad.net' in mirrors, has_ppa == 'true')
                        if has_ppa == 'true':
                            self.assertIn('[signed-by=/fixture/ppa.gpg]', mirrors)
                        self.assertEqual('file://' in mirrors, local_repo)
                        self.assertEqual('--bindmounts' in args, local_repo)
                        if local_repo:
                            self.assertEqual(args[args.index('--bindmounts') + 1], str(root))
                        self.assertNotIn('archive.ubuntu.com', ' '.join(args))


if __name__ == '__main__':
    unittest.main()
