"""Stage already-published Debian 13 packages from approved release repositories."""

import argparse
import gzip
import hashlib
import json
import os
import re
import subprocess
import tempfile
from collections import defaultdict
from pathlib import Path

# Each new publisher owns only its named Debian packages. Enforce the reverse
# mapping as well, including architecture-specific assets outside the image manifest.
COMPONENTS = {
    "cpeter1207/rpt-advanced-resolver-adapter": (
        {"librptadv-system-resolver1", "librptadv-system-resolver-dev", "librptadv-system-resolver1-dbgsym"},
        {"amd64", "arm64"},
    ),
    "cpeter1207/rpt-advanced-hwmon-adapter": (
        {"librptadv-system-hwmon1", "librptadv-system-hwmon-dev", "librptadv-system-hwmon1-dbgsym"},
        {"amd64", "arm64"},
    ),
    "cpeter1207/rpt-advanced-gpiod-adapter": (
        {"librptadv-system-gpiod1", "librptadv-system-gpiod-dev", "librptadv-system-gpiod1-dbgsym"},
        {"amd64", "arm64"},
    ),
    "cpeter1207/rpt-advanced-jitter-adapter": (
        {"librptadv-system-jitter1", "librptadv-system-jitter-dev", "librptadv-system-jitter1-dbgsym"},
        {"amd64", "arm64"},
    ),
    "cpeter1207/rpt-advanced-media": (
        {
            "rpt-advanced-media", "rpt-advanced-media-dbgsym",
            "librptadv-audio-crosspoint1", "librptadv-audio-crosspoint1-dbgsym",
            "librptadv-audio-crosspoint-dev",
        },
        {"amd64", "arm64"},
    ),
    "cpeter1207/rptadv-sip-adapter": (
        {
            "librptadv-sip-adapter2", "librptadv-sip-adapter2-dbgsym",
            "librptadv-sip-adapter-dev",
        },
        {"amd64", "arm64"},
    ),
    "cpeter1207/rpt-advanced-management-releases": (
        {"rpt-advanced-management", "rpt-advanced-management-dbgsym"}, {"amd64", "arm64"}
    ),
    "cpeter1207/rpt-advanced-asl-gateway": (
        {
            "rpt-advanced-asl-gateway", "rpt-advanced-asl-gateway-dbgsym",
            "librptadv-gateway-pcm1", "librptadv-gateway-pcm1-dbgsym", "librptadv-gateway-pcm-dev",
        },
        {"amd64", "arm64"},
    ),
    "cpeter1207/rpt-advanced-lang-en-us": ({"rpt-advanced-lang-en-us"}, {"all"}),
    "cpeter1207/rpt-advanced-lang-af": ({"rpt-advanced-lang-af"}, {"all"}),
    "cpeter1207/rpt-advanced-lang-ca": ({"rpt-advanced-lang-ca"}, {"all"}),
    "cpeter1207/rpt-advanced-lang-hr": ({"rpt-advanced-lang-hr"}, {"all"}),
    "cpeter1207/rpt-advanced-lang-es": ({"rpt-advanced-lang-es"}, {"all"}),
    "cpeter1207/rpt-advanced-lang-fr": ({"rpt-advanced-lang-fr"}, {"all"}),
    "cpeter1207/rpt-advanced-lang-da": ({"rpt-advanced-lang-da"}, {"all"}),
    "cpeter1207/rpt-advanced-lang-de": ({"rpt-advanced-lang-de"}, {"all"}),
    "cpeter1207/rpt-advanced-lang-id": ({"rpt-advanced-lang-id"}, {"all"}),
    "cpeter1207/rpt-advanced-lang-ms": ({"rpt-advanced-lang-ms"}, {"all"}),
    "cpeter1207/rpt-advanced-lang-it": ({"rpt-advanced-lang-it"}, {"all"}),
    "cpeter1207/rpt-advanced-lang-pt-br": ({"rpt-advanced-lang-pt-br"}, {"all"}),
    "cpeter1207/rpt-advanced-lang-pt-pt": ({"rpt-advanced-lang-pt-pt"}, {"all"}),
    "cpeter1207/rpt-advanced-lang-ja": ({"rpt-advanced-lang-ja"}, {"all"}),
    "cpeter1207/rpt-advanced-lang-nb": ({"rpt-advanced-lang-nb"}, {"all"}),
    "cpeter1207/rpt-advanced-lang-nl": ({"rpt-advanced-lang-nl"}, {"all"}),
    "cpeter1207/rpt-advanced-lang-nn": ({"rpt-advanced-lang-nn"}, {"all"}),
    "cpeter1207/rpt-advanced-lang-sv": ({"rpt-advanced-lang-sv"}, {"all"}),
    "cpeter1207/rpt-advanced-lang-zh-hans": ({"rpt-advanced-lang-zh-hans"}, {"all"}),
    "cpeter1207/rpt-advanced-lang-zh-hant": ({"rpt-advanced-lang-zh-hant"}, {"all"}),
} | {
    f"cpeter1207/{library}": (
        {f"{library}1", f"{library}1-dbgsym", f"{library}-dev"}, {"amd64", "arm64"}
    )
    for library in ("librptadvstatus", "librptadvcontrollerapi", "librptadvmedia")
} | {
    f"cpeter1207/{service}": ({service, f"{service}-dbgsym"}, {"amd64", "arm64"})
    for service in (
        "rpt-advanced-api", "rpt-advanced-echolink-gateway",
        "rpt-advanced-phone-gateway", "rpt-advanced-webrtc-gateway",
    )
}
OWNERS = {package: repo for repo, (packages, _) in COMPONENTS.items() for package in packages}
PUBLISHERS = frozenset(f"cpeter1207/{name}" for name in (
    "USBRadioPlus", "rate_adjusting_pcm_ring", "rpt_advanced", "rpt-advanced-defaults",
    "rpt-advanced-web-console", "rpt-advanced-watchdog", "rptadv-codec-adapters",
    "rptadv-ffmpeg-adapter", "rptadv-gpio-adapter", "rptadv-hamlib-adapter",
    "rptadv-portaudio-alsa-adapter", "rptadv-rnnoise-adapter", "rptadv-samplerate-adapter",
    "librptadvctcss", "librptadvdcs", "librptadvradio", "librptadvsignaling", "librptadvsquelch",
    "librptadvdtmf", "librptadvecholink", "librptadviax2", "librptadvremote", "librptadvschedule",
    "librptadvtone", "librptadvmorse", "librptadvtemplate",
)) | COMPONENTS.keys()
MANIFEST = "release-manifest.json"
TAG = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.]+)?")
SHA256 = re.compile(r"[a-f0-9]{64}")
DEB = re.compile(r"([a-z0-9][a-z0-9+.-]+)_[A-Za-z0-9.+~_-]+_(amd64|arm64|all)\.deb")
VERSION = re.compile(r"[A-Za-z0-9+.:~_-]+")
ARCHIVE = "https://cpeter1207.github.io/USBRadioPlus/dists/trixie"
LEGACY_ASL = {"usbradioplus-asl3105", "usbradioplus-asl3105-dbgsym"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def download(url, target):
    subprocess.run(["curl", "--fail", "--silent", "--show-error", "--location",
                    "--connect-timeout", "15", "--max-time", "120",
                    "--retry", "3", "--retry-all-errors", "--proto", "=https", "--proto-redir", "=https",
                    "-o", str(target), "--", url], check=True)


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def asset_digest(asset, prefix):
    name = asset["name"]
    require(asset["browser_download_url"] == prefix + name, f"Invalid release URL for {name}")
    digest = asset["digest"].removeprefix("sha256:")
    require(asset["digest"] == f"sha256:{digest}" and SHA256.fullmatch(digest),
            f"Missing GitHub SHA-256 for {name}")
    require(type(asset["size"]) is int and asset["size"] > 0, f"Missing GitHub size for {name}")
    return digest


def checked_asset(asset, prefix, target, fetch=download):
    digest = asset_digest(asset, prefix)
    name = asset["name"]
    fetch(prefix + name, target)
    require(target.stat().st_size == asset["size"] and sha256(target) == digest,
            f"GitHub SHA-256 or size mismatch for {name}")


def debian_fields(path):
    result = subprocess.check_output(
        ["dpkg-deb", "--field", path, "Package", "Version", "Architecture"], text=True
    )
    return dict(line.split(": ", 1) for line in result.splitlines())


def is_trixie(filename, package, version=""):
    return (
        not re.search(r"_debian12_|\.deb12(?:[+_-]|$)", filename)
        and not re.search(r"\.deb12(?:[+~-]|$)", version)
        and package not in LEGACY_ASL
    )


def already_indexed(index, package, architecture, version, digest):
    for installed, indexed_digest in index.get((package, architecture), ()):
        if digest == indexed_digest:
            return True
        if version == installed:
            print(f"::warning::Retaining immutable {package} {version} ({architecture}); "
                  "public release has a different SHA-256")
            return True
        if version and subprocess.run(["dpkg", "--compare-versions", installed, "gt", version],
                                      check=False).returncode == 0:
            return True
    return False


def stage_release(repository, release, architecture, output, index, fetch=download, *, pinned_digest=None):
    """Return false only when an approved historical release has no manifest."""
    tag = release["tag_name"]
    require(repository in PUBLISHERS and TAG.fullmatch(tag), "Invalid approved release identity")
    require(not release["draft"] and release["published_at"], f"Unpublished release: {repository}/{tag}")
    prefix = f"https://github.com/{repository}/releases/download/{tag}/"
    assets = {asset["name"]: asset for asset in release["assets"]}
    require(len(assets) == len(release["assets"]), f"Duplicate GitHub assets for {repository}/{tag}")
    if pinned_digest is not None:
        require(assets.get(MANIFEST, {}).get("digest") == pinned_digest,
                f"Published manifest changed during reconciliation: {repository}/{tag}")
    if MANIFEST not in assets:
        require(repository not in COMPONENTS, f"{repository} requires a release manifest")
        return False
    with tempfile.TemporaryDirectory(dir=output) as work:
        temporary = Path(work)
        manifest_path = temporary / MANIFEST
        checked_asset(assets[MANIFEST], prefix, manifest_path, fetch)
        manifest = json.loads(manifest_path.read_bytes())
        require((manifest["repository"], manifest["tag"]) == (repository, tag)
                and set(manifest["sources"]) == {repository},
                f"Manifest does not describe {repository}/{tag}")
        annotated = {}
        versions = {}
        for entry in manifest["packages"]:
            url = entry["url"]
            name = url.removeprefix(prefix)
            package, arch, version = entry["package"], entry["architecture"], entry["version"]
            match = DEB.fullmatch(name)
            require(
                url == prefix + name and match and match.groups() == (package, arch)
                and arch in ("arm64", "all") and VERSION.fullmatch(version)
                and entry["source"] == repository
                and name in assets and assets[name]["digest"] == "sha256:" + entry["sha256"]
                and SHA256.fullmatch(entry["sha256"]),
                f"Invalid published package manifest entry: {repository}/{tag}/{name}",
            )
            require((package, arch) not in versions, f"Duplicate manifest package: {package} {arch}")
            versions[(package, arch)] = version
            if is_trixie(name, package, version):
                annotated[name] = (package, arch, version)
        require(annotated, f"No Debian 13 packages in {repository}/{tag}")
        if architecture == "arm64":
            selected = annotated
        else:
            selected = {}
            for name in assets:
                match = DEB.fullmatch(name)
                if not match:
                    continue
                package, arch = match.groups()
                if arch != "amd64" or not is_trixie(name, package):
                    continue
                # The image manifest is ARM64/all. A different amd64 filename
                # is fine; only use the arm64 version to skip an exact-version
                # download when the released filename substantiates it.
                candidate = versions.get((package, "arm64"))
                named_version = name.removeprefix(package + "_").removesuffix("_amd64.deb")
                named_version = named_version.removesuffix("_debian13")
                upstream = candidate.split(":", 1)[-1] if candidate else None
                version = candidate if upstream and named_version in (upstream, upstream.replace("~", ".")) else None
                selected[name] = (package, arch, version)
        ready = []
        for name, (package, arch, version) in selected.items():
            if repository in COMPONENTS or package in OWNERS:
                require(OWNERS.get(package) == repository and arch in COMPONENTS[repository][1],
                        f"Unapproved publisher or architecture for {name}")
            asset = assets[name]
            digest = asset_digest(asset, prefix)
            if already_indexed(index, package, arch, version, digest):
                continue
            staged = temporary / name
            checked_asset(asset, prefix, staged, fetch)
            fields = debian_fields(staged)
            require(fields["Package"] == package and fields["Architecture"] == arch
                    and (version is None or fields["Version"] == version),
                    f"Debian metadata does not match {repository}/{tag}/{name}")
            if not is_trixie(name, package, fields["Version"]):
                continue
            if already_indexed(index, package, arch, fields["Version"], digest):
                continue
            target = output / name
            require(not target.exists() or sha256(target) == digest,
                    f"Conflicting candidate asset name: {name}")
            ready.append((staged, target))
        for staged, target in ready:
            staged.replace(target)
    return True


def read_index(index):
    records = defaultdict(list)
    for stanza in gzip.decompress(index).decode().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in stanza.splitlines()
                      if ": " in line and not line[0].isspace())
        if "Package" in fields:
            key = fields["Package"], fields["Architecture"]
            records[key].append((fields["Version"], fields["SHA256"]))
    return records


def signed_index(architecture, keyring, fingerprint):
    require(re.fullmatch(r"[A-F0-9]{40}", fingerprint), "Invalid APT signing fingerprint")
    relative = f"main/binary-{architecture}/Packages.gz"
    with tempfile.TemporaryDirectory() as work:
        release, packages = (Path(work) / name for name in ("InRelease", "Packages.gz"))
        for _ in range(3):
            download(f"{ARCHIVE}/InRelease", release)
            status = subprocess.check_output(
                ["gpgv", "--status-fd", "1", "--keyring", keyring, release], text=True
            )
            require(any(line.startswith(f"[GNUPG:] VALIDSIG {fingerprint} ")
                        for line in status.splitlines()), "Unexpected APT archive signer")
            contents = release.read_text()
            require("Codename: trixie\n" in contents, "Invalid signed suite")
            sha_section = contents.split("\nSHA256:\n", 1)[1].split("\n-----", 1)[0]
            checksum = [line.split()[:2] for line in sha_section.splitlines()
                        if line.startswith(" ") and line.split()[-1] == relative]
            require(len(checksum) == 1, f"No signed index for {architecture}")
            digest, size = checksum[0]
            download(f"{ARCHIVE}/{relative}", packages)
            if packages.stat().st_size == int(size) and sha256(packages) == digest:
                return read_index(packages.read_bytes())
        raise ValueError("Signed release and live Packages.gz did not match after three attempts")


def api(path):
    return json.loads(subprocess.check_output(["gh", "api", path]))


def resolve_cohort():
    cohort = {}
    for approved in sorted(PUBLISHERS):
        rows = api(f"repos/{approved}/releases?per_page=30")
        eligible = [row for row in rows if not row["draft"] and row["published_at"]
                    and any(asset["name"] == MANIFEST for asset in row["assets"])]
        if not eligible:
            print(f"No public package manifest yet for {approved}; skipping publisher")
            continue
        release = max(eligible, key=lambda row: row["published_at"])
        tag = release["tag_name"]
        require(TAG.fullmatch(tag), f"Invalid published tag for {approved}")
        asset = next(item for item in release["assets"] if item["name"] == MANIFEST)
        asset_digest(asset, f"https://github.com/{approved}/releases/download/{tag}/")
        cohort[approved] = {"tag": tag, "manifest_digest": asset["digest"]}
    return cohort


def exact_release(repository, tag):
    require(repository in PUBLISHERS and TAG.fullmatch(tag), "Unapproved repository or tag")
    release = api(f"repos/{repository}/releases/tags/{tag}")
    require(release["tag_name"] == tag, "GitHub returned a different release tag")
    return release



def resolve_pair(repository, tag, watchdog_tag):
    """Pin exactly the controller and watchdog, never a broader release set."""
    require(repository == "cpeter1207/rpt_advanced" and TAG.fullmatch(tag)
            and TAG.fullmatch(watchdog_tag),
            "Paired intake requires the exact controller publisher and both release tags")
    cohort = {}
    for publisher, chosen in ((repository, tag), ("cpeter1207/rpt-advanced-watchdog", watchdog_tag)):
        release = exact_release(publisher, chosen)
        manifests = [asset for asset in release["assets"] if asset["name"] == MANIFEST]
        require(not release["draft"] and release["published_at"] and len(manifests) == 1,
                f"Paired intake requires one public release manifest: {publisher}/{chosen}")
        manifest = manifests[0]
        asset_digest(manifest, f"https://github.com/{publisher}/releases/download/{chosen}/")
        cohort[publisher] = {"tag": chosen, "manifest_digest": manifest["digest"]}
    return cohort


def action_output(key, value):
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as stream:
        print(f"{key}={value}", file=stream)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    resolve = commands.add_parser("resolve")
    resolve.add_argument("--repository", default="")
    resolve.add_argument("--tag", default="")
    resolve.add_argument("--watchdog-tag", default="")
    stage = commands.add_parser("stage")
    stage.add_argument("--repository", default="")
    stage.add_argument("--tag", default="")
    stage.add_argument("--cohort", default="")
    stage.add_argument("--architecture", choices=("amd64", "arm64"), required=True)
    stage.add_argument("--keyring", type=Path, required=True)
    stage.add_argument("--fingerprint", required=True)
    stage.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "resolve":
        cohort = (resolve_pair(args.repository, args.tag, args.watchdog_tag)
                  if args.repository or args.tag or args.watchdog_tag else resolve_cohort())
        action_output("cohort", json.dumps(cohort, separators=(",", ":")))
        return
    if args.cohort:
        cohort = json.loads(args.cohort)
        require(not args.repository and not args.tag and isinstance(cohort, dict)
                and set(cohort) <= PUBLISHERS,
                "Invalid pinned reconciliation cohort")
    else:
        require(args.repository and args.tag, "A release requires both publisher and tag")
        cohort = {args.repository: {"tag": args.tag}}
    index = signed_index(args.architecture, args.keyring.resolve(), args.fingerprint)
    args.output.mkdir(parents=True, exist_ok=True)
    legacy = False
    for repository, pinned in cohort.items():
        release = exact_release(repository, pinned["tag"])
        legacy = not stage_release(repository, release, args.architecture, args.output, index,
                                   pinned_digest=pinned["manifest_digest"] if args.cohort else None)
    action_output("legacy", str(legacy).lower())


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
        raise SystemExit(f"Signed archive intake: {error}") from error
