import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/resolve-deb-version.sh"


class ResolveDebVersionTest(unittest.TestCase):
    def resolve(self, versions, apt_status=0, ppa_entries=None, builds=None, extra_env=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            records = "".join(
                f"Package: fcitx5\nVersion: {version}\n\n" for version in versions
            )
            (root / "records").write_text(records)
            apt = root / "apt-cache"
            apt.write_text(
                '#!/bin/sh\ncat "$FIXTURE"\nexit "$APT_STATUS"\n'
            )
            apt.chmod(0o755)
            output = root / "output"
            env = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}",
                       FIXTURE=str(root / "records"), APT_STATUS=str(apt_status),
                       GITHUB_OUTPUT=str(output))
            for key in ("OWNER", "PPA", "SERIES", "PPA_STATE_FILE"):
                env.pop(key, None)
            if ppa_entries is not None:
                (root / "history").write_text(json.dumps({"entries": ppa_entries}))
                (root / "builds").write_text(json.dumps({"entries": builds or []}))
                curl = root / "curl"
                curl.write_text(
                    '#!/bin/sh\n'
                    'case "$*" in *getBuilds*) cat "$BUILDS";; *) cat "$HISTORY";; esac\n'
                )
                curl.chmod(0o755)
                env.update(
                    HISTORY=str(root / "history"),
                    BUILDS=str(root / "builds"),
                    OWNER="test",
                    PPA="fcitx5",
                    SERIES="noble",
                )
            if extra_env:
                env.update({k: str(v) for k, v in extra_env.items()})
            result = subprocess.run(
                ["bash", str(SCRIPT), "fcitx5"], env=env,
                capture_output=True, text=True,
            )
            state_path = env.get("PPA_STATE_FILE")
            state_data = json.loads(Path(state_path).read_text()) if state_path and Path(state_path).exists() else None
            return result, output.read_text() if output.exists() else "", state_data

    def test_latest_version_regardless_of_record_order(self):
        for versions in (["5.1.21-1", "5.1.22-1"],
                         ["5.1.22-1", "5.1.21-1"],
                         ["5.1.22-1", "5.1.22-1"]):
            with self.subTest(versions=versions):
                result, output, _ = self.resolve(versions)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(output, "deb_version=5.1.22-1\n")
                self.assertEqual(result.stdout, output)

    def test_debian_version_order(self):
        for versions, expected in [
            (["1.0-9", "1.0-10"], "1.0-10"),
            (["2.0~rc1-1", "2.0-1"], "2.0-1"),
            (["9.0-1", "1:1.0-1"], "1:1.0-1"),
        ]:
            with self.subTest(versions=versions):
                result, output, _ = self.resolve(versions)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(output, f"deb_version={expected}\n")

    def test_large_output_is_fully_consumed(self):
        result, output, _ = self.resolve(["5.1.21-1"] * 10000 + ["5.1.22-1"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(output, "deb_version=5.1.22-1\n")

    def test_missing_version_fails(self):
        result, output, _ = self.resolve([])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot resolve deb version", result.stdout)
        self.assertEqual(output, "")

    def test_apt_failure_does_not_publish_partial_result(self):
        result, output, _ = self.resolve(["5.1.22-1"], apt_status=100)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(output, "")

    def test_resolves_target_ppa_revision_and_persists_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "ppa-state.json"
            entries = [
                {
                    "source_package_version": "5.1.25-2~noble1~ppa1",
                    "status": "Deleted",
                    "self_link": "https://fixture/ppa1",
                    "distro_series_link": "https://api.launchpad.net/1.0/ubuntu/noble",
                },
                {
                    "source_package_version": "5.1.25-2~noble1~ppa2",
                    "status": "Published",
                    "self_link": "https://fixture/ppa2",
                    "distro_series_link": "https://api.launchpad.net/1.0/ubuntu/noble",
                },
            ]
            result, output, state = self.resolve(
                ["5.1.25-2"],
                ppa_entries=entries,
                builds=[{"buildstate": "Successfully built"}],
                extra_env={"PPA_STATE_FILE": state_file},
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                output,
                "deb_version=5.1.25-2\nppa_version=5.1.25-2~noble1~ppa2\n",
            )
            self.assertEqual(state["deb_version"], "5.1.25-2")
            self.assertEqual(state["history"]["active_version"], "5.1.25-2~noble1~ppa2")
            self.assertEqual(state["history"]["target_version"], "5.1.25-2~noble1~ppa2")

    def test_resolves_next_ppa_revision_when_previous_failed(self):
        entries = [{
            "source_package_version": "5.1.25-2~noble1~ppa1",
            "status": "Published",
            "self_link": "https://fixture/ppa1",
            "distro_series_link": "https://api.launchpad.net/1.0/ubuntu/noble",
        }]
        result, output, _ = self.resolve(
            ["5.1.25-2"],
            ppa_entries=entries,
            builds=[{"buildstate": "Failed to build"}],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ppa_version=5.1.25-2~noble1~ppa2\n", output)

    def test_unknown_ppa_state_fails(self):
        entries = [{
            "source_package_version": "5.1.25-2~noble1~ppa1",
            "status": "Deleted",
            "self_link": "https://fixture/ppa1",
            "distro_series_link": "https://api.launchpad.net/1.0/ubuntu/noble",
        }]
        result, output, _ = self.resolve(["5.1.25-2"], ppa_entries=entries)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("ppa_version=", output)


if __name__ == "__main__":
    unittest.main()
