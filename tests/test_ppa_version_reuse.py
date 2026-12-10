import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from build_deps_fixture import local_packages, source_control

ROOT = Path(__file__).resolve().parents[1]


class PpaVersionReuseTest(unittest.TestCase):
    series = 'noble'

    @property
    def version(self):
        return f'1.1.16-1~{self.series}1~ppa1'

    def run_build(self, status, cache=False, failure=False, buildstate="Successfully built",
                  changesfile_url=None, download_failure=False, precomputed_state=False):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            entries = [{'source_package_version': self.version, 'status': status, 'self_link': 'https://fixture/source',
                        'distro_series_link': f'https://api.launchpad.net/1.0/ubuntu/{self.series}'}]
            build_entry = {'buildstate': buildstate, 'arch_tag': 'amd64'}
            if changesfile_url:
                build_entry['changesfile_url'] = changesfile_url
            (root / 'builds').write_text(json.dumps({'entries': [build_entry]}))
            (root / 'history').write_text(json.dumps({'entries': entries}))
            (root / 'old').write_text(json.dumps({'entries': [{
                'source_package_version': f'1.1.15-2~{self.series}1~ppa1',
                'status': 'Published'}]}))
            (root / 'control').write_text(source_control('libime'))
            download_action = 'exit 22' if download_failure else 'cat "$FIXTURE/history"'
            mocks = {
                'apt-get': 'mkdir -p libime-1.1.16/debian; cp "$FIXTURE/control" libime-1.1.16/debian/control',
                'dpkg-parsechangelog': "echo 1.1.16-1",
                'curl': 'echo "$*" >> "$FIXTURE/curl-calls"; '
                        'case "$*" in *+files/*|*build.changes*) ' + download_action + ';; '
                        '*getBuilds*) cat "$FIXTURE/builds";; *--get*) cat "$FIXTURE/old";; *) '
                        + ('exit 22' if failure else 'cat "$FIXTURE/history"') + ';; esac',
                # Stop before packaging/signing/building; exercise real version decisions.
                'dch': 'exit 77',
            }
            for name, body in mocks.items():
                path = root / name
                path.write_text('#!/bin/sh\n' + body + '\n')
                path.chmod(0o755)
            cache_dir = root / 'cache'
            cache_dir.mkdir()
            repo = root / 'repo'
            repo.mkdir()
            (repo / 'Packages').write_text(local_packages(self.series))
            if cache:
                control = root / 'pkg/DEBIAN'
                control.mkdir(parents=True)
                (control / 'control').write_text(
                    f'Package: libime\nVersion: {self.version}\nArchitecture: amd64\n'
                    'Maintainer: Test <test@example.org>\nDescription: fixture\n')
                subprocess.run(['dpkg-deb', '--build', str(control.parent), str(cache_dir / 'libime.deb')],
                               check=True, capture_output=True)
                subprocess.run(['python3', str(ROOT / 'scripts/deb-cache.py'), 'record',
                                'libime', self.version, 'amd64', str(cache_dir)], check=True)
            env = dict(os.environ, PATH=f'{root}:{os.environ["PATH"]}',
                       FIXTURE=str(root), OWNER='test', PPA='test', SERIES=self.series,
                       GPG_KEY_ID='test', GITHUB_WORKSPACE=str(ROOT),
                       DEB_CACHE_DIR=str(cache_dir), DEBFULLNAME='Test',
                       LOCAL_REPO_DIR=str(repo),
                       SOURCE_ARTIFACT_DIR=str(root / 'source-artifact'),
                       DEBEMAIL='test@example.org')
            if precomputed_state:
                state_file = root / 'ppa-state.json'
                state_file.write_text(json.dumps({
                    'deb_version': '1.1.16-1',
                    'history': {
                        'max_n': '1',
                        'active_version': self.version,
                        'target_version': self.version,
                        'state': 'success',
                        'builds': [build_entry],
                    },
                }))
                env['PPA_STATE_FILE'] = str(state_file)
            result = subprocess.run(['bash', str(ROOT / 'scripts/build-and-upload.sh'),
                                     'libime'], env=env, text=True, capture_output=True)
            metadata = root / 'source-artifact/source-upload.json'
            self.source_metadata = json.loads(metadata.read_text()) if metadata.exists() else None
            calls = root / 'curl-calls'
            self.curl_calls = calls.read_text().splitlines() if calls.exists() else []
            return result

    def test_active_history_reuses_version_on_cache_miss(self):
        for status in ('Pending', 'Published'):
            with self.subTest(status=status):
                result = self.run_build(status)
                self.assertIn(f'Target PPA version: {self.version}\n', result.stdout)
                self.assertIn('rebuild for cache (no dput)', result.stdout)
                self.assertEqual(result.returncode, 77, result.stderr)

    def test_active_history_skips_on_cache_hit(self):
        result = self.run_build('Published', cache=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('cache hit; skip.', result.stdout)
        self.assertIs(self.source_metadata['upload_required'], False)
        self.assertEqual(self.source_metadata['version'], self.version)
        self.assertEqual(self.source_metadata['series'], self.series)

    def test_inactive_history_blocks(self):
        for status in ('Deleted', 'Superseded', 'Obsolete'):
            with self.subTest(status=status):
                result = self.run_build(status)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn('Target PPA version:', result.stdout)
                self.assertNotIn('no dput', result.stdout)

    def test_failed_build_allocates_next_revision(self):
        result = self.run_build('Published', cache=True, buildstate='Failed to build')
        self.assertIn(f'Target PPA version: 1.1.16-1~{self.series}1~ppa2\n', result.stdout)
        self.assertNotIn('no dput', result.stdout)

    def test_running_build_does_not_bump(self):
        for state in ('Currently building', 'Needs building', 'Dependency wait'):
            result = self.run_build('Published', buildstate=state)
            self.assertIn(f'Target PPA version: {self.version}\n', result.stdout)
            self.assertIn('no dput', result.stdout)

    def test_uncertain_build_stops(self):
        for state in ('Chroot problem', 'Cancelled build', 'unexpected'):
            result = self.run_build('Published', buildstate=state)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('Target PPA version:', result.stdout)

    def test_history_failure_stops_version_allocation(self):
        result = self.run_build('Published', failure=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('Target PPA version:', result.stdout)

    def test_launchpad_download_failure_falls_back_to_local_rebuild(self):
        result = self.run_build(
            'Published',
            changesfile_url='https://launchpad.net/fixture/+files/build.changes',
            download_failure=True,
        )
        self.assertIn(f'Target PPA version: {self.version}\n', result.stdout)
        self.assertIn('rebuild for cache (no dput)', result.stdout)
        self.assertIn('falling back to local rebuild', result.stderr)
        self.assertEqual(result.returncode, 77, result.stderr)

    def test_reuses_precomputed_ppa_state_without_requerying_launchpad(self):
        result = self.run_build('Published', cache=True, precomputed_state=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('cache hit; skip.', result.stdout)
        self.assertEqual(self.curl_calls, [])


class ResolutePpaVersionReuseTest(PpaVersionReuseTest):
    series = 'resolute'


if __name__ == '__main__':
    unittest.main()
