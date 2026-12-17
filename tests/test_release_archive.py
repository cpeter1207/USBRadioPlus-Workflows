"""Exercise release intake with real Debian package metadata and a local asset store."""

import gzip
import hashlib
import importlib.util
import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from functools import partial
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "actions/stage-release-archive/stage.py"
REPO = "cpeter1207/librptadvctcss"
MANAGEMENT = "cpeter1207/rpt-advanced-management-releases"
CATALOG = "rpt-advanced-lang-en-us"
STATUS = "librptadvstatus"
AUTHORING = "librptadvcontrollerapi"
MEDIA = "librptadvmedia"
ASL_GATEWAY = "rpt-advanced-asl-gateway"
ASL_PCM_PACKAGES = (
    "librptadv-gateway-pcm1", "librptadv-gateway-pcm1-dbgsym", "librptadv-gateway-pcm-dev",
)
SERVICES = (
    "rpt-advanced-api", "rpt-advanced-asl-gateway", "rpt-advanced-echolink-gateway",
    "rpt-advanced-phone-gateway", "rpt-advanced-webrtc-gateway", "rpt-advanced-media",
)
TAG = "v9.8.7"


class ReleaseIntake(unittest.TestCase):
    """Only verified new Debian 13 artifacts reach staging."""

    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.directory = Path(self.scratch.name)
        self.repository = REPO
        self.assets = {}
        self.output = self.directory / "output"
        self.output.mkdir()

    @property
    def prefix(self):
        return f"https://github.com/{self.repository}/releases/download/{TAG}/"

    def module(self):
        self.assertTrue(SCRIPT.is_file(), "the manifest-driven staging entry point is missing")
        spec = importlib.util.spec_from_file_location("archive_stage", SCRIPT)
        stage = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(stage)
        return stage

    def add_package(self, name, arch, *, fields=None, filename=None, version="9.8.7-1"):
        source = self.directory / (name + "-" + arch) / "DEBIAN"
        source.mkdir(parents=True)
        declared_name, actual_version, actual_arch = fields or (name, version, arch)
        (source / "control").write_text(
            f"Package: {declared_name}\nVersion: {actual_version}\nArchitecture: {actual_arch}\n"
            "Maintainer: Archive Fixture <test@example.com>\nDescription: Release archive fixture\n"
        )
        filename = filename or f"{name}_{version}_{arch}.deb"
        path = self.directory / filename
        subprocess.run(["dpkg-deb", "--build", str(source.parent), str(path)],
                       check=True, capture_output=True)
        digest = self.add_asset(filename, path.read_bytes())
        return {
            "package": name,
            "version": version,
            "architecture": arch,
            "url": self.prefix + filename,
            "sha256": digest,
            "source": self.repository,
        }

    def add_asset(self, name, data):
        self.assets[name] = data
        return hashlib.sha256(data).hexdigest()

    def release(self, packages):
        if packages is not None:
            source = {"url": self.prefix + "source.tar.gz", "sha256": "0" * 64}
            manifest = {
                "repository": self.repository,
                "tag": TAG,
                "packages": packages,
                "sources": {self.repository: source},
            }
            self.add_asset("release-manifest.json", json.dumps(manifest).encode())
        return {
            "draft": False,
            "published_at": "2026-12-13T00:00:00Z",
            "tag_name": TAG,
            "assets": [
                {
                    "name": name,
                    "browser_download_url": self.prefix + name,
                    "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
                    "size": len(data),
                }
                for name, data in self.assets.items()
            ],
        }

    def download(self, url, output):
        self.assertTrue(url.startswith(self.prefix), url)
        output.write_bytes(self.assets[url.removeprefix(self.prefix)])

    def run_stage(self, metadata, arch, *, index=None, download=None):
        return self.module().stage_release(self.repository, metadata, arch, self.output, index or {},
                                           download or self.download)

    def test_language_release_contains_one_portable_catalog(self):
        self.repository = f"cpeter1207/{CATALOG}"
        package = self.add_package(CATALOG, "all")
        release = self.release([package])
        for arch in ("arm64", "amd64"):
            self.assertTrue(self.run_stage(release, arch))
        self.assertEqual([p.name for p in self.output.iterdir()], [f"{CATALOG}_9.8.7-1_all.deb"])

    def assert_translated_release_stages_only_its_portable_catalog(self, name, other):
        self.repository = f"cpeter1207/{name}"
        package = self.add_package(name, "all")
        release = self.release([package])
        for arch in ("arm64", "amd64"):
            self.assertTrue(self.run_stage(release, arch))
        installed = self.output / f"{name}_9.8.7-1_all.deb"
        self.assertEqual(list(self.output.iterdir()), [installed])
        installed.unlink()
        for wrong in (self.add_package(name, "arm64"), self.add_package(CATALOG, "all"),
                      self.add_package(other, "all")):
            with self.subTest(package=wrong["package"], arch=wrong["architecture"]):
                with self.assertRaisesRegex(ValueError, "publisher"):
                    self.run_stage(self.release([wrong]), "arm64")
                self.assertEqual(list(self.output.iterdir()), [])

    def test_croatian_release_stages_only_its_portable_catalog(self):
        self.assert_translated_release_stages_only_its_portable_catalog(
            "rpt-advanced-lang-hr", "rpt-advanced-lang-es")

    def test_catalan_release_stages_only_its_portable_catalog(self):
        self.assert_translated_release_stages_only_its_portable_catalog(
            "rpt-advanced-lang-ca", "rpt-advanced-lang-es")

    def test_afrikaans_release_stages_only_its_portable_catalog(self):
        self.assert_translated_release_stages_only_its_portable_catalog(
            "rpt-advanced-lang-af", "rpt-advanced-lang-es")

    def test_stage_cli_dispatches_exact_portable_publisher(self):
        name = "rpt-advanced-lang-af"
        self.repository = f"cpeter1207/{name}"
        package = self.add_package(name, "all")
        release = self.release([package])
        manifest = next(asset for asset in release["assets"]
                        if asset["name"] == "release-manifest.json")
        cohort = {self.repository: {"tag": TAG, "manifest_digest": manifest["digest"]}}
        output = self.directory / "github-output"
        arguments = [
            str(SCRIPT), "stage", "--architecture", "arm64", "--keyring",
            str(self.directory / "keyring"), "--fingerprint", "A" * 40,
            "--output", str(self.output),
        ]
        stage = self.module()
        with (patch.object(stage, "signed_index", return_value={}),
              patch.object(stage, "api", return_value=release) as request,
              patch.object(stage, "stage_release", partial(stage.stage_release, fetch=self.download)),
              patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)})):
            with patch.object(sys, "argv", arguments + ["--repository", self.repository, "--tag", TAG]):
                stage.main()
            with patch.object(sys, "argv", arguments + ["--cohort", json.dumps(cohort)]):
                stage.main()
            self.assertEqual([call.args for call in request.call_args_list],
                             [(f"repos/{self.repository}/releases/tags/{TAG}",)] * 2)
            unapproved = "cpeter1207/unapproved-language"
            request.reset_mock()
            with patch.object(sys, "argv", arguments + ["--repository", unapproved, "--tag", TAG]):
                with self.assertRaisesRegex(ValueError, "Unapproved repository or tag"):
                    stage.main()
            request.assert_not_called()
        self.assertEqual(output.read_text(), "legacy=false\n" * 2)
        self.assertEqual([path.name for path in self.output.iterdir()], [f"{name}_9.8.7-1_all.deb"])

    def test_spanish_release_stages_only_its_portable_catalog(self):
        self.assert_translated_release_stages_only_its_portable_catalog(
            "rpt-advanced-lang-es", "rpt-advanced-lang-fr")

    def test_french_release_stages_only_its_portable_catalog(self):
        self.assert_translated_release_stages_only_its_portable_catalog(
            "rpt-advanced-lang-fr", "rpt-advanced-lang-es")

    def test_german_release_stages_only_its_portable_catalog(self):
        self.assert_translated_release_stages_only_its_portable_catalog(
            "rpt-advanced-lang-de", "rpt-advanced-lang-fr")

    def test_italian_release_stages_only_its_portable_catalog(self):
        self.assert_translated_release_stages_only_its_portable_catalog(
            "rpt-advanced-lang-it", "rpt-advanced-lang-de")

    def test_brazilian_portuguese_stages_only_its_portable_catalog(self):
        self.assert_translated_release_stages_only_its_portable_catalog(
            "rpt-advanced-lang-pt-br", "rpt-advanced-lang-it")

    def test_japanese_release_stages_only_its_portable_catalog(self):
        self.assert_translated_release_stages_only_its_portable_catalog(
            "rpt-advanced-lang-ja", "rpt-advanced-lang-pt-br")

    def test_european_portuguese_release_stages_only_its_portable_catalog(self):
        self.assert_translated_release_stages_only_its_portable_catalog(
            "rpt-advanced-lang-pt-pt", "rpt-advanced-lang-pt-br")

    def test_dutch_release_stages_only_its_portable_catalog(self):
        self.assert_translated_release_stages_only_its_portable_catalog(
            "rpt-advanced-lang-nl", "rpt-advanced-lang-zh-hant")

    def test_traditional_mandarin_release_stages_only_its_portable_catalog(self):
        self.assert_translated_release_stages_only_its_portable_catalog(
            "rpt-advanced-lang-zh-hant", "rpt-advanced-lang-nl")

    def test_simplified_mandarin_release_stages_only_its_portable_catalog(self):
        self.assert_translated_release_stages_only_its_portable_catalog(
            "rpt-advanced-lang-zh-hans", "rpt-advanced-lang-zh-hant")

    def test_norwegian_bokmal_release_stages_only_its_portable_catalog(self):
        self.assert_translated_release_stages_only_its_portable_catalog(
            "rpt-advanced-lang-nb", "rpt-advanced-lang-nn")

    def test_norwegian_nynorsk_release_stages_only_its_portable_catalog(self):
        self.assert_translated_release_stages_only_its_portable_catalog(
            "rpt-advanced-lang-nn", "rpt-advanced-lang-nb")

    def test_danish_release_stages_only_its_portable_catalog(self):
        self.assert_translated_release_stages_only_its_portable_catalog(
            "rpt-advanced-lang-da", "rpt-advanced-lang-de")

    def test_malay_release_stages_only_its_portable_catalog(self):
        self.assert_translated_release_stages_only_its_portable_catalog(
            "rpt-advanced-lang-ms", "rpt-advanced-lang-id")

    def test_indonesian_release_stages_only_its_portable_catalog(self):
        self.assert_translated_release_stages_only_its_portable_catalog(
            "rpt-advanced-lang-id", "rpt-advanced-lang-sv")

    def test_swedish_release_stages_only_its_portable_catalog(self):
        self.assert_translated_release_stages_only_its_portable_catalog(
            "rpt-advanced-lang-sv", "rpt-advanced-lang-zh-hans")

    def test_other_repositories_cannot_publish_the_translated_catalogs(self):
        for name in ("rpt-advanced-lang-hr", "rpt-advanced-lang-ca",
                     "rpt-advanced-lang-af", "rpt-advanced-lang-es",
                     "rpt-advanced-lang-fr",
                     "rpt-advanced-lang-de", "rpt-advanced-lang-it",
                     "rpt-advanced-lang-pt-br", "rpt-advanced-lang-pt-pt",
                     "rpt-advanced-lang-ja", "rpt-advanced-lang-nl",
                     "rpt-advanced-lang-sv", "rpt-advanced-lang-zh-hans",
                     "rpt-advanced-lang-zh-hant", "rpt-advanced-lang-id",
                     "rpt-advanced-lang-ms", "rpt-advanced-lang-da",
                     "rpt-advanced-lang-nb", "rpt-advanced-lang-nn"):
            with self.subTest(package=name):
                package = self.add_package(name, "all")
                with self.assertRaisesRegex(ValueError, "publisher"):
                    self.run_stage(self.release([package]), "arm64")
        self.assertEqual(list(self.output.iterdir()), [])

    def test_language_release_refuses_native_and_unrelated_payloads(self):
        self.repository = f"cpeter1207/{CATALOG}"
        with self.assertRaisesRegex(ValueError, "manifest"):
            self.run_stage(self.release(None), "arm64")
        bad = self.add_package(CATALOG, "arm64")
        with self.assertRaisesRegex(ValueError, "publisher"):
            self.run_stage(self.release([bad]), "arm64")
        package = self.add_package(CATALOG, "all")
        for arch in ("amd64", "all"):
            extra = self.add_package("unrelated", arch)
            entries = [package] if arch == "amd64" else [package, extra]
            with self.subTest(arch=arch), self.assertRaisesRegex(ValueError, "publisher"):
                self.run_stage(self.release(entries), "amd64" if arch == "amd64" else "arm64")
        self.assertFalse(any(self.output.iterdir()))

    def test_status_release_stages_architecture_pairs(self):
        self.assert_library_pair(STATUS)

    def test_authoring_release_stages_architecture_pairs(self):
        self.assert_library_pair(AUTHORING)

    def test_media_release_stages_architecture_pairs(self):
        self.assert_library_pair(MEDIA)

    def assert_library_pair(self, library):
        self.repository = f"cpeter1207/{library}"
        names = (f"{library}1", f"{library}1-dbgsym", f"{library}-dev")
        arm = [self.add_package(name, "arm64") for name in names]
        for name in names:
            self.add_package(name, "amd64")
        release = self.release(arm)
        for arch in ("arm64", "amd64"):
            self.assertTrue(self.run_stage(release, arch))
        self.assertEqual({p.name for p in self.output.iterdir()}, {
            f"{name}_9.8.7-1_{arch}.deb" for name in names for arch in ("arm64", "amd64")
        })

    def test_component_packages_require_their_own_publisher(self):
        cases = [(CATALOG, "all")]
        cases.extend((f"{lib}1", "arm64") for lib in (STATUS, AUTHORING, MEDIA))
        cases.extend((service + suffix, "arm64") for service in SERVICES for suffix in ("", "-dbgsym"))
        for name, arch in cases:
            entry = self.add_package(name, arch)
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "publisher"):
                self.run_stage(self.release([entry]), "arm64")
        self.assertFalse(any(self.output.iterdir()))

    def test_management_public_release_stages_native_runtime_and_debug_packages(self):
        self.repository = MANAGEMENT
        self.assert_service_packages("rpt-advanced-management")

    def test_services_stage_only_their_native_release_pairs(self):
        for service in SERVICES:
            with self.subTest(service=service):
                self.repository = f"cpeter1207/{service}"
                self.assets.clear()
                self.output = self.directory / f"{service}-output"
                self.output.mkdir()
                with self.assertRaisesRegex(ValueError, "manifest"):
                    self.run_stage(self.release(None), "arm64")
                self.assert_service_packages(service)

    def test_service_rejects_all_and_unrelated_native_debug_packages(self):
        self.repository = "cpeter1207/rpt-advanced-api"
        wrong_arch = self.add_package("rpt-advanced-api", "all")
        with self.assertRaisesRegex(ValueError, "publisher"):
            self.run_stage(self.release([wrong_arch]), "arm64")
        self.assets.clear()
        runtime = self.add_package("rpt-advanced-api", "arm64")
        self.add_package("rpt-advanced-media-dbgsym", "amd64")
        with self.assertRaisesRegex(ValueError, "publisher"):
            self.run_stage(self.release([runtime]), "amd64")
        self.assertFalse(any(self.output.iterdir()))

    def assert_service_packages(self, service):
        names = (service, f"{service}-dbgsym")
        arm = [self.add_package(name, "arm64") for name in names]
        for name in names:
            self.add_package(name, "amd64")
        release = self.release(arm)
        for arch in ("arm64", "amd64"):
            self.assertTrue(self.run_stage(release, arch))
        self.assertEqual({path.name for path in self.output.iterdir()}, {
            f"{name}_9.8.7-1_{arch}.deb" for name in names for arch in ("arm64", "amd64")
        })

    def test_asl_pcm_intake_adds_native_packages_without_replacing_signed_daemon(self):
        self.repository = f"cpeter1207/{ASL_GATEWAY}"
        daemon = (ASL_GATEWAY, f"{ASL_GATEWAY}-dbgsym")
        arches = ("arm64", "amd64")
        version = "0.1.0~alpha1-1"
        entries = {
            (package, architecture): self.add_package(package, architecture, version=version)
            for package in (*daemon, *ASL_PCM_PACKAGES)
            for architecture in arches
        }
        release = self.release([entry for (_, arch), entry in entries.items() if arch == "arm64"])
        signed = {
            (name, arch): [(version, "a" * 64)] for name in daemon for arch in arches
        }
        requested = []

        def download(url, output):
            requested.append(url)
            self.download(url, output)

        for arch in arches:
            with self.subTest(arch=arch):
                self.assertTrue(self.run_stage(release, arch, index=signed, download=download))
        self.assertEqual(
            set(requested) - {self.prefix + "release-manifest.json"},
            {entry["url"] for (name, _), entry in entries.items() if name in ASL_PCM_PACKAGES},
        )
        self.assertEqual(
            {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in self.output.iterdir()},
            {
                entry["url"].removeprefix(self.prefix): entry["sha256"]
                for (name, _), entry in entries.items()
                if name in ASL_PCM_PACKAGES
            },
        )

    def test_asl_pcm_intake_does_not_accept_portable_or_unlisted_pcm_assets(self):
        self.repository = f"cpeter1207/{ASL_GATEWAY}"
        daemon = self.add_package(ASL_GATEWAY, "arm64")
        invalid_assets = [
            *((package, "all") for package in ASL_PCM_PACKAGES),
            ("librptadv-gateway-pcm2", "arm64"),
            ("librptadv-gateway-pcm-extra", "amd64"),
        ]
        for name, arch in invalid_assets:
            with self.subTest(name=name, arch=arch), self.assertRaisesRegex(ValueError, "publisher"):
                invalid = self.add_package(name, arch)
                entries = [daemon] if arch == "amd64" else [daemon, invalid]
                self.run_stage(self.release(entries), "amd64" if arch == "amd64" else "arm64")
            self.assertFalse(any(self.output.iterdir()))


    def test_other_publishers_cannot_stage_asl_pcm_packages(self):
        anchor = self.add_package(REPO.split("/")[1], "arm64")
        for package in ASL_PCM_PACKAGES:
            for arch in ("arm64", "amd64"):
                with self.subTest(package=package, arch=arch):
                    entry = self.add_package(package, arch)
                    manifest = [entry] if arch == "arm64" else [anchor]
                    with self.assertRaisesRegex(ValueError, "publisher"):
                        self.run_stage(self.release(manifest), arch)
                    self.assertFalse(any(self.output.iterdir()))
                    self.assets.pop(entry["url"].removeprefix(self.prefix))

    def test_optional_leaf_native_assets_have_only_their_exact_owner(self):
        stage = self.module()
        for adapter in ("resolver", "hwmon", "gpiod", "jitter"):
            repository = f"cpeter1207/rpt-advanced-{adapter}-adapter"
            runtime = f"librptadv-system-{adapter}1"
            packages = {runtime, f"{runtime}-dbgsym", f"librptadv-system-{adapter}-dev"}
            with self.subTest(repository=repository):
                self.assertEqual(stage.COMPONENTS[repository], (packages, {"amd64", "arm64"}))
                self.assertIn(repository, stage.PUBLISHERS)
                for name in packages:
                    self.assertEqual(stage.OWNERS[name], repository)
                    self.assertEqual(
                        [owner for owner, (names, _) in stage.COMPONENTS.items() if name in names],
                        [repository],
                    )
                self.assertNotIn(f"cpeter1207/rptadv-{adapter}-adapter", stage.COMPONENTS)
                self.assertNotIn(f"librptadv-{adapter}-adapter1", stage.OWNERS)
                self.repository = repository
                self.assets.clear()
                arm = [self.add_package(name, "arm64") for name in sorted(packages)]
                amd = [self.add_package(name, "amd64") for name in sorted(packages)]
                release = self.release(arm)
                output_names = set()
                for arch, entries in (("amd64", amd), ("arm64", arm)):
                    self.assertTrue(self.run_stage(release, arch))
                    for entry in entries:
                        asset_name = entry["url"].removeprefix(self.prefix)
                        output_names.add(asset_name)
                        self.assertEqual(
                            hashlib.sha256((self.output / asset_name).read_bytes()).hexdigest(),
                            entry["sha256"],
                        )
                self.assertEqual({path.name for path in self.output.iterdir()}, output_names)
                for path in self.output.iterdir():
                    path.unlink()

    def test_optional_leaf_refuses_portable_packages_aliases_and_other_publishers(self):
        for adapter in ("resolver", "hwmon", "gpiod", "jitter"):
            canonical = f"cpeter1207/rpt-advanced-{adapter}-adapter"
            runtime = f"librptadv-system-{adapter}1"
            for repository, name, arch in (
                (canonical, runtime, "all"),
                (canonical, f"librptadv-{adapter}-adapter1", "arm64"),
                ("cpeter1207/rpt_advanced", runtime, "arm64"),
            ):
                with self.subTest(repo=repository, name=name, arch=arch):
                    self.repository = repository
                    self.assets.clear()
                    entry = self.add_package(name, arch)
                    with self.assertRaisesRegex(ValueError, "publisher"):
                        self.run_stage(self.release([entry]), "arm64")
                    self.assertFalse(any(self.output.iterdir()))

    def test_combined_media_and_sip_intake_accepts_only_exact_native_owner(self):
        components = {
            "cpeter1207/rpt-advanced-media": (
                "librptadv-audio-crosspoint1",
                "librptadv-audio-crosspoint1-dbgsym",
                "librptadv-audio-crosspoint-dev",
            ),
            "cpeter1207/rptadv-sip-adapter": (
                "librptadv-sip-adapter2",
                "librptadv-sip-adapter2-dbgsym",
                "librptadv-sip-adapter-dev",
            ),
        }
        stage = self.module()
        for repository, packages in components.items():
            self.assets.clear()
            for package in packages:
                with self.subTest(repo=repository, package=package):
                    self.assertEqual(stage.OWNERS.get(package), repository)
                    self.assertEqual(stage.COMPONENTS[repository][1], {"amd64", "arm64"})
                    self.assertTrue(
                        all(package not in stage.COMPONENTS[other][0] for other in components if other != repository)
                    )
            self.repository = repository
            assets = [self.add_package(package, arch) for package in packages for arch in ("amd64", "arm64")]
            release = self.release([asset for asset in assets if "_arm64.deb" in asset["url"]])
            for arch in ("amd64", "arm64"):
                self.assertTrue(self.run_stage(release, arch))
            for asset in assets:
                path = self.output / asset["url"].removeprefix(self.prefix)
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), asset["sha256"])

    def test_management_requires_public_publisher_and_manifest(self):
        stage = self.module()
        with patch.object(stage, "api") as api:
            for repo in (MANAGEMENT.removesuffix("-releases"), "other/rpt-advanced-management-releases"):
                with self.assertRaisesRegex(ValueError, "Unapproved repository"):
                    stage.exact_release(repo, TAG)
            api.assert_not_called()
        self.repository = MANAGEMENT
        with self.assertRaisesRegex(ValueError, "manifest"):
            self.run_stage(self.release(None), "arm64", download=self.fail)

    def test_management_rejects_unrelated_manifest_and_native_only_packages(self):
        self.repository = MANAGEMENT
        runtime = self.add_package("rpt-advanced-management", "arm64")
        for arch in ("arm64", "amd64"):
            with self.subTest(arch=arch), self.assertRaisesRegex(ValueError, "publisher"):
                extra = self.add_package("rpt-advanced-management-extra", arch)
                self.run_stage(self.release([runtime, extra] if arch == "arm64" else [runtime]), arch)
            self.assets.pop(extra["url"].split("/")[-1])
        self.assertEqual(list(self.output.iterdir()), [])

    def test_other_approved_publishers_cannot_stage_management(self):
        package = self.add_package("rpt-advanced-management", "arm64")
        with self.assertRaisesRegex(ValueError, "publisher"):
            self.run_stage(self.release([package]), "arm64")
        self.assertEqual(list(self.output.iterdir()), [])

    def test_management_rejects_architecture_independent_packages(self):
        self.repository = MANAGEMENT
        package = self.add_package("rpt-advanced-management", "all")
        with self.assertRaisesRegex(ValueError, "publisher"):
            self.run_stage(self.release([package]), "arm64")
        self.assertEqual(list(self.output.iterdir()), [])

    def test_new_arm64_all_and_debug_names_are_staged(self):
        release = self.release([
            self.add_package("standalone-new-dependency", "arm64"),
            self.add_package("librptadvctcss-new3-dbgsym", "arm64"),
            self.add_package("librptadvctcss-new-doc", "all"),
            self.add_package("librptadvctcss-other3", "arm64", version="9.8.7-1.deb12"),
        ])
        self.assertTrue(self.run_stage(release, "arm64"))
        self.assertEqual({path.name for path in self.output.iterdir()}, {
            "standalone-new-dependency_9.8.7-1_arm64.deb",
            "librptadvctcss-new3-dbgsym_9.8.7-1_arm64.deb",
            "librptadvctcss-new-doc_9.8.7-1_all.deb",
        })

    def test_amd64_assets_can_use_a_different_normalized_filename(self):
        arm = self.add_package("librptadvctcss-new3", "arm64", version="9.8.7~alpha1")
        amd = self.add_package("librptadvctcss-new3", "amd64", version="9.8.7~alpha1",
                               filename="librptadvctcss-new3_9.8.7.alpha1_debian13_amd64.deb")
        native_only = self.add_package("native-platform-diagnostics", "amd64")
        self.assertTrue(self.run_stage(self.release([arm]), "amd64"))
        self.assertEqual({path.name for path in self.output.iterdir()}, {
            amd["url"].split("/")[-1], native_only["url"].split("/")[-1],
        })

    def test_legacy_without_manifest_defers_without_downloading_any_artifacts(self):
        self.add_package("librptadvctcss2", "arm64")
        self.assertFalse(self.run_stage(self.release(None), "arm64", download=self.fail))
        self.assertEqual(list(self.output.iterdir()), [])

    def test_signed_exact_newer_and_equal_version_conflicts_are_no_ops(self):
        exact = self.add_package("librptadvctcss-same3", "arm64")
        older = self.add_package("librptadvctcss-older3", "arm64")
        conflict = self.add_package("librptadvctcss-conflict3", "arm64")
        index = {
            ("librptadvctcss-same3", "arm64"): [("9.8.7-1", exact["sha256"])],
            ("librptadvctcss-older3", "arm64"): [("9.8.8-1", "1" * 64)],
            ("librptadvctcss-conflict3", "arm64"): [("9.8.7-1", "2" * 64)],
        }
        seen = []

        def download(url, output):
            seen.append(url)
            self.download(url, output)

        self.assertTrue(self.run_stage(self.release([exact, older, conflict]), "arm64", index=index,
                                       download=download))
        self.assertEqual(seen, [self.prefix + "release-manifest.json"])
        self.assertEqual(list(self.output.iterdir()), [])

    def test_newer_native_payload_is_staged_and_republished_idempotently(self):
        name = "librptadvctcss-new3"
        native = self.add_package(name, "amd64", version="9.8.7-1")
        release = self.release([self.add_package(name, "arm64", version="9.8.6-1")])
        filename = native["url"].rsplit("/", 1)[-1]
        installed = (name, "amd64")
        fetched = []

        def download(url, output):
            fetched.append(url)
            self.download(url, output)

        # The differently versioned native asset has no manifest version to
        # pre-check. An older installed version must not suppress the upgrade.
        index = {installed: [("9.8.6-1", "1" * 64)]}
        self.assertTrue(self.run_stage(release, "amd64", index=index, download=download))
        target = self.output / filename
        self.assertEqual(hashlib.sha256(target.read_bytes()).hexdigest(), native["sha256"])
        self.assertTrue(self.run_stage(release, "amd64", index=index, download=download))
        self.assertEqual(list(self.output.iterdir()), [target])
        target.unlink()

        # An immutable equal version can only be identified after reading the
        # native package metadata if the filename did not match the manifest.
        fetched.clear()
        index = {installed: [("9.8.7-1", "2" * 64)]}
        self.assertTrue(self.run_stage(release, "amd64", index=index, download=download))
        self.assertEqual(fetched, [self.prefix + "release-manifest.json", native["url"]])
        self.assertEqual(list(self.output.iterdir()), [])

    def test_debian12_native_metadata_is_skipped_despite_trixie_filename(self):
        name = "librptadvctcss-new3"
        self.add_package(name, "amd64", version="9.8.7-1.deb12",
                         filename=f"{name}_9.8.7-1_debian13_amd64.deb")
        release = self.release([self.add_package(name, "arm64", version="9.8.6-1")])
        self.assertTrue(self.run_stage(release, "amd64"))
        self.assertEqual(list(self.output.iterdir()), [])

    def test_archive_snapshot_retries_until_signed_digest_matches(self):
        stage = self.module()
        catalog = "rpt-advanced-lang-af"
        digest = "a" * 64
        packages = gzip.compress((
            f"Package: {catalog}\nArchitecture: all\nVersion: 1.0.0-1\n"
            f"SHA256: {digest}\nDescription: Fluent catalog\n Encoded messages\n\n"
        ).encode())
        relative = "main/binary-amd64/Packages.gz"
        checksum = hashlib.sha256(packages).hexdigest()
        release = (
            "-----BEGIN PGP SIGNED MESSAGE-----\nHash: SHA256\n\n"
            f"Codename: trixie\nSHA256:\n {checksum} {len(packages)} {relative}\n"
            "-----BEGIN PGP SIGNATURE-----\n"
        ).encode()
        fingerprint = "A" * 40
        keyring = self.directory / "archive.gpg"
        status = f"[GNUPG:] NEWSIG\n[GNUPG:] VALIDSIG {fingerprint} key-metadata\n"
        inrelease_url = f"{stage.ARCHIVE}/InRelease"
        packages_url = f"{stage.ARCHIVE}/{relative}"

        def run_case(responses, signer_status=status):
            pending = iter(responses)

            def curl(args, *, check):
                self.assertTrue(check)
                self.assertEqual(args[0], "curl")
                self.assertEqual(args[args.index("--proto") + 1], "=https")
                self.assertEqual(args[args.index("--proto-redir") + 1], "=https")
                expected_url, payload = next(pending)
                self.assertEqual(args[-1], expected_url)
                Path(args[args.index("-o") + 1]).write_bytes(payload)

            def verify(args, *, text):
                self.assertTrue(text)
                self.assertEqual(args[:-1], ["gpgv", "--status-fd", "1", "--keyring", keyring])
                self.assertEqual(Path(args[-1]).name, "InRelease")
                return signer_status

            with (patch.object(stage.subprocess, "run", side_effect=curl),
                  patch.object(stage.subprocess, "check_output", side_effect=verify)):
                try:
                    return stage.signed_index("amd64", keyring, fingerprint)
                finally:
                    self.assertEqual(list(pending), [])

        good = (inrelease_url, release)
        short = (packages_url, b"out of date")
        wrong_hash = (packages_url, bytes(len(packages)))
        correct = (packages_url, packages)
        self.assertEqual(run_case([good, short, good, wrong_hash, good, correct]),
                         {(catalog, "all"): [("1.0.0-1", digest)]})
        with self.assertRaisesRegex(ValueError, "after three attempts"):
            run_case([good, wrong_hash] * 3)
        with self.assertRaisesRegex(ValueError, "Unexpected APT archive signer"):
            run_case([good], status.replace(fingerprint, "B" * 40))
        with self.assertRaisesRegex(ValueError, "Invalid signed suite"):
            run_case([(inrelease_url, release.replace(b"trixie", b"bookworm"))])
        with self.assertRaisesRegex(ValueError, "No signed index"):
            run_case([(inrelease_url, release.replace(b"binary-amd64", b"binary-arm64"))])
        with self.assertRaisesRegex(ValueError, "Invalid APT signing fingerprint"):
            stage.signed_index("amd64", keyring, "invalid")

    def test_archive_cli_resolves_and_formats_safe_failures(self):
        self.repository = "cpeter1207/rpt-advanced-lang-af"
        release = self.release([self.add_package("rpt-advanced-lang-af", "all")])
        manifest = next(asset for asset in release["assets"]
                        if asset["name"] == "release-manifest.json")
        output = self.directory / "github-output"

        def query(args):
            self.assertEqual(args[:2], ["gh", "api"])
            rows = [release] if args[2] == f"repos/{self.repository}/releases?per_page=30" else []
            return json.dumps(rows).encode()

        with (patch.object(sys, "argv", [str(SCRIPT), "resolve"]),
              patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}),
              patch.object(subprocess, "check_output", side_effect=query)):
            runpy.run_path(str(SCRIPT), run_name="__main__")
        self.assertEqual(json.loads(output.read_text().removeprefix("cohort=")),
                         {self.repository: {"tag": TAG, "manifest_digest": manifest["digest"]}})
        sentinel = output.read_bytes()
        with (patch.object(sys, "argv", [str(SCRIPT), "resolve", "--repository",
                                        self.repository, "--tag", TAG]),
              patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}),
              patch.object(subprocess, "check_output") as external,
              self.assertRaisesRegex(SystemExit, "^Signed archive intake: Paired intake requires")):
            runpy.run_path(str(SCRIPT), run_name="__main__")
        external.assert_not_called()
        self.assertEqual(output.read_bytes(), sentinel)

    def test_release_digest_and_native_identity_are_checked(self):
        entry = self.add_package("librptadvctcss-new3", "arm64",
                                 fields=("librptadvctcss-new3", "9.8.6-1", "arm64"))
        release = self.release([entry])
        with self.assertRaisesRegex(ValueError, "Debian metadata"):
            self.run_stage(release, "arm64")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.assets["release-manifest.json"] += b"."
            self.run_stage(release, "arm64")
        self.assertEqual(list(self.output.iterdir()), [])

    def test_a_manifest_replacement_between_matrix_jobs_fails(self):
        entry = self.add_package("librptadvctcss-new3", "arm64")
        release = self.release([entry])
        with self.assertRaisesRegex(ValueError, "manifest changed"):
            self.module().stage_release(REPO, release, "arm64", self.output, {},
                                        self.download, pinned_digest="sha256:" + "0" * 64)
        self.assertEqual(list(self.output.iterdir()), [])

    def test_resolver_accepts_approved_publishers_yet_to_release(self):
        stage = self.module()
        release = self.release([self.add_package("standalone-new-dependency", "arm64")])
        other = "cpeter1207/approved-unreleased"
        with patch.object(stage, "PUBLISHERS", {REPO, other}), patch.object(
            stage, "api", side_effect=lambda path: [release] if path.startswith(f"repos/{REPO}/") else []
        ):
            cohort = stage.resolve_cohort()
        digest = next(asset["digest"] for asset in release["assets"] if asset["name"] == "release-manifest.json")
        self.assertEqual(cohort, {REPO: {"tag": TAG, "manifest_digest": digest}})


    def test_paired_resolver_pins_only_two_exact_public_manifests(self):
        stage = self.module()
        controller = "cpeter1207/rpt_advanced"
        watchdog = "cpeter1207/rpt-advanced-watchdog"
        tags = ("v0.1.0-alpha36", "v0.1.0-alpha4")

        def response(repository, tag):
            return {
                "tag_name": tag,
                "draft": False,
                "published_at": "2026-12-16T00:00:00Z",
                "assets": [{
                    "name": "release-manifest.json",
                    "browser_download_url": f"https://github.com/{repository}/releases/download/{tag}/release-manifest.json",
                    "size": 1,
                    "digest": "sha256:" + ("a" if repository == controller else "b") * 64,
                }],
            }

        with patch.object(stage, "exact_release", side_effect=response) as fetch:
            cohort = stage.resolve_pair(controller, *tags)
            self.assertEqual([(controller, tags[0]), (watchdog, tags[1])],
                             [call.args for call in fetch.call_args_list])
        self.assertEqual(cohort, {
            controller: {"tag": tags[0], "manifest_digest": "sha256:" + "a" * 64},
            watchdog: {"tag": tags[1], "manifest_digest": "sha256:" + "b" * 64},
        })
        for choice in ("cpeter1207/rpt-advanced-lang-it", watchdog):
            with self.assertRaisesRegex(ValueError, "exact controller"):
                stage.resolve_pair(choice, *tags)
        with self.assertRaisesRegex(ValueError, "both release tags"):
            stage.resolve_pair(controller, tags[0], "")
        for alteration in ({"draft": True}, {"published_at": None}, {"assets": []}):
            with patch.object(stage, "exact_release",
                              side_effect=lambda repository, tag: response(repository, tag) | alteration):
                with self.assertRaisesRegex(ValueError, "one public release manifest"):
                    stage.resolve_pair(controller, *tags)


if __name__ == "__main__":
    unittest.main()
