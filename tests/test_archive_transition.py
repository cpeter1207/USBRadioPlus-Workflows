"""Exercise the pre-sign workflow guard against reprepro's actual candidate DB."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import textwrap
import unittest


REPREPRO = shutil.which("reprepro")
WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/packages.yml"


@unittest.skipUnless(REPREPRO, "reprepro is needed for the archive integration fixture")
class ArchiveTransitionTests(unittest.TestCase):
    def test_transition_candidates(self):
        workflow = WORKFLOW.read_text()
        start = workflow.index("          declare -A split_minimum=")
        end = workflow.index('          reprepro -b "$PUBLIC_DIR" export', start)
        guard = textwrap.dedent(workflow[start:end])
        self.assertIn("reprepro --export=never", workflow[:start])

        controller = "rpt-advanced"
        app = "app-rpt-advanced"
        api = "rpt-advanced-api"
        watchdog = "rpt-advanced-watchdog"
        arches = ("amd64", "arm64")
        old = {(name, arch): 35 for name in (controller, app) for arch in arches}
        old[watchdog, "all"] = 3
        old.update({(api, arch): 1 for arch in arches})
        passive_api = {(api, arch): 2 for arch in arches}
        split_api = {(api, arch): 3 for arch in arches}
        controller_update = {(name, arch): 36 for name in (controller, app) for arch in arches}
        watchdog_update = {(watchdog, "all"): 4}
        pair = old | controller_update | watchdog_update
        full = pair | split_api
        cases = {
            "old and unrelated": (old | {("example-unrelated", "all"): 1}, ""),
            "passive API alpha2 first": (old | passive_api, ""),
            "controller only": (old | split_api | controller_update, watchdog),
            "watchdog only": (old | split_api | watchdog_update, controller),
            "no API upgrade": (pair, api),
            "full pair with passive API alpha2": (pair | passive_api, api),
            "missing arm64 app": ({k: v for k, v in full.items() if k != (app, "arm64")}, app),
            "full transition with API alpha3": (full, ""),
            "spurious old controller asset": (full | {(controller, "amd64", "older"): 35}, ""),
        }
        for name, (packages, missing) in cases.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                self.check_database(Path(directory), packages, guard, missing)

    def check_database(self, root, packages, guard, missing):
        repo = root / "repo"
        (repo / "conf").mkdir(parents=True)
        (repo / "conf/distributions").write_text(
            "Codename: trixie\nArchitectures: amd64 arm64\nComponents: main\n"
        )
        for source, alpha in packages.items():
            name, arch, *_ = source
            version = f"0.1.0~alpha{alpha}-1"
            tree = root / "deb"
            (tree / "DEBIAN").mkdir(parents=True, exist_ok=True)
            (tree / "DEBIAN/control").write_text(
                f"Package: {name}\nVersion: {version}\nArchitecture: {arch}\n"
                "Maintainer: Test <test@example.org>\nSection: utils\nPriority: optional\n"
                "Description: Disposable archive test fixture\n"
            )
            package = root / f"{name}_{version}_{arch}.deb"
            subprocess.run(["dpkg-deb", "--build", tree, package], check=True, capture_output=True)
            listing = [REPREPRO, "--export=never", "-b", repo, "includedeb", "trixie", package]
            subprocess.run(listing, check=True, capture_output=True)
        self.assertFalse((repo / "dists/trixie/Release").exists())
        result = subprocess.run(
            ["bash", "-euo", "pipefail", "-c", guard],
            env={**os.environ, "PUBLIC_DIR": str(repo)},
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, bool(missing), result.stderr)
        if missing:
            self.assertIn("Refusing to sign incomplete controller/watchdog transition", result.stderr)
            self.assertIn(missing, result.stderr)
        else:
            subprocess.run([REPREPRO, "-b", repo, "export"], check=True, capture_output=True)
            self.assertTrue((repo / "dists/trixie/Release").is_file())
