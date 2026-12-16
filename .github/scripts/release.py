"""Prepare and publish one tested Chaathans release in GitHub Actions."""

import hashlib
import json
import os
import plistlib
from pathlib import Path
import re
import subprocess
import sys
import time
import tomllib
import zipfile
from urllib.error import HTTPError
from urllib.request import urlopen

REPOSITORY = "adarshdigievo/chaathans"
API = f"repos/{REPOSITORY}"
VERSION = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
CHECKSUMS = "SHA256SUMS"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def command(*args):
    return subprocess.check_output(args, text=True).strip()


def version_of(manifest):
    project = tomllib.loads(manifest)["project"]
    version = project["version"]
    require(project["name"] == "chaathans" and re.fullmatch(VERSION, version),
            "Expected a stable three-part Chaathans version.")
    return version


def numbers(version):
    return tuple(map(int, version.split(".")))


def output(key, value):
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as stream:
        print(f"{key}={value}", file=stream)


def candidate(event, commit):
    ref = event["ref"]
    if event["deleted"] or (ref == "refs/heads/main" and event["created"]):
        return None
    require(re.fullmatch("[0-9a-f]{40}", commit), "Invalid event object ID.")
    require(not event["forced"], "A forced push cannot start a release.")
    sha = command("git", "rev-parse", f"{commit}^{{commit}}")
    command("git", "merge-base", "--is-ancestor", sha, "refs/remotes/origin/main")
    version = version_of(command("git", "show", f"{sha}:pyproject.toml"))
    if ref == "refs/heads/main":
        before = event["before"]
        if before == "0" * 40:
            return None
        require(re.fullmatch("[0-9a-f]{40}", before), "Invalid previous main commit.")
        command("git", "merge-base", "--is-ancestor", before, sha)
        if not command("git", "ls-tree", "--name-only", before, "--", "pyproject.toml"):
            return None
        previous = version_of(command("git", "show", f"{before}:pyproject.toml"))
        if version == previous:
            return None
        require(numbers(version) > numbers(previous), "Release version decreased.")
    else:
        require(ref == f"refs/tags/v{version}", "Tag must match the package version.")
        require(command("git", "rev-parse", f"{ref}^{{commit}}") == sha, "Tag target changed.")
    return version, sha


def distribution_names(version):
    return {f"chaathans-{version}.tar.gz", f"chaathans-{version}-py3-none-any.whl"}


def update_key_hash():
    return hashlib.sha256(os.getenv("CHAATHANS_SPARKLE_PUBLIC_KEY", "").encode()).hexdigest()


def verify_build_keys(directory):
    # Selective matrix reruns can mix artifacts from different configurations.
    for target in ("windows-x64", "linux-x64", "linux-arm64", "macos-x64", "macos-arm64"):
        marker = directory / f"chaathans-native-{target}" / "update-key.sha256"
        require(marker.is_file() and not marker.is_symlink() and marker.stat().st_size == 64
                and marker.read_text(encoding="ascii") == update_key_hash(),
                f"Update key changed for {target}. Rebuild all desktop packages.")


def inventory(directory, version, *, sparkle=False):
    verify_build_keys(directory)
    product = f"Chaathans-{version}"
    groups = {
        "chaathans-python": distribution_names(version),
        "chaathans-native-windows-x64": {f"{product}-win-x64-Setup.exe", f"{product}-full.nupkg", "*.msix"},
    }
    if sparkle:
        groups["chaathans-native-windows-x64"].add(f"{product}-full.nupkg.sig")
    for arch, deb_arch in (("x64", "amd64"), ("arm64", "arm64")):
        groups[f"chaathans-native-macos-{arch}"] = {
            f"{product}-{arch}.dmg", f"Chaathans-darwin-{arch}-{version}.zip",
        }
        if sparkle:
            groups[f"chaathans-native-macos-{arch}"].add(f"Chaathans-darwin-{arch}-{version}.zip.sig")
        groups[f"chaathans-native-linux-{arch}"] = {
            f"{product}-{arch}.AppImage", f"Chaathans-linux-{arch}-{version}.zip",
            f"chaathans_{version}_{deb_arch}.deb",
        }
        if sparkle:
            groups[f"chaathans-native-linux-{arch}"].add(f"{product}-{arch}.AppImage.sig")
    result = {}
    for group, expected in groups.items():
        folder = directory / group
        for file in sorted(folder.iterdir()):
            require(file.is_file() and not file.is_symlink() and file.stat().st_size,
                    f"Invalid artifact {file}.")
            if group == "chaathans-native-windows-x64" and file.name == f"{product} Setup.exe":
                file = file.rename(folder / f"{product}-win-x64-Setup.exe")
            name = file.name
            if name == "update-key.sha256" and group.startswith("chaathans-native-"):
                continue  # CI build metadata stays out of the published release.
            if group == "chaathans-native-windows-x64" and name.endswith(".msix"):
                require(name in {f"{product}-win-x64-local-unsigned.msix", f"{product}-win-x64-store.msix"},
                        f"Unrecognized MSIX {name}.")
                key = "*.msix"
            else:
                key = name
            require(key in expected and name not in result, f"Unexpected asset {file}.")
            expected.remove(key)
            result[name] = file
        require(not expected, f"Missing assets in {group}: {sorted(expected)}")
    return result


def file_hash(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def api(path, *args):
    return json.loads(command("gh", "api", f"{API}/{path}", *args))


def check_target(tag, sha, create=False):
    comparison = api(f"compare/{sha}...main")
    require(comparison["status"] in {"ahead", "identical"}, "Release commit is no longer on main.")
    ref = f"refs/tags/{tag}"
    refs = [row for row in api(f"git/matching-refs/tags/{tag}") if row["ref"] == ref]
    if not refs and create:
        api("git/refs", "-X", "POST", "-f", f"ref={ref}", "-f", f"sha={sha}")
        return
    require(len(refs) == 1, "Release tag missing.")
    target = refs[0]["object"]
    while target["type"] == "tag":
        target = api(f"git/tags/{target['sha']}")["object"]
    require(target["type"] == "commit" and target["sha"] == sha, "Release tag points to another commit.")


def releases():
    # The list endpoint includes drafts for our contents-write job.
    pages = api("releases?per_page=100", "--paginate", "--slurp")
    return [release for page in pages for release in page]


def verify_release(release, tag, sha):
    require(release["tag_name"] == tag and not release["prerelease"]
            and f"<!-- chaathans-source {sha} -->" in (release["body"] or ""),
            "Existing release does not belong to this source commit.")


def draft(tag, sha):
    existing = [release for release in releases() if release["tag_name"] == tag]
    require(len(existing) < 2, f"Multiple releases use {tag}.")
    if existing:
        release = existing[0]
        verify_release(release, tag, sha)
        return release
    # The tag already exists. GitHub ignores target_commitish in this case.
    notes = (f"<!-- chaathans-source {sha} -->\n\n"
             "Download the desktop app for your computer under **Assets**. "
             "**Windows and Linux packages are in alpha.**\n\n"
             "- On **macOS**, choose the ad hoc signed DMG for Apple Silicon (arm64) or Intel (x64).\n"
             "- On **Windows**, use the x64 Setup executable for direct installation. "
             "The installer and MSIX are unsigned.\n"
             "- On **Linux**, choose the Debian package or AppImage for your processor.\n\n"
             "Open **Settings → Updates** to check GitHub. Choose **Update and restart** when available "
             "or download the installer for your system. "
             f"[Installation and signing details](https://github.com/{REPOSITORY}/blob/{tag}/docs/RELEASING.md#desktop-signing-and-updates)")
    return api("releases", "-X", "POST", "-f", f"tag_name={tag}", "-f", f"body={notes}",
               "-f", f"name=Chaathans {tag[1:]}", "-F", "draft=true", "-F", "generate_release_notes=true")


def asset_records(release_id):
    assets = api(f"releases/{release_id}/assets?per_page=100")
    return {asset["name"]: asset for asset in assets}


def digest(asset):
    value = asset.get("digest") or ""
    require(asset["state"] == "uploaded" and asset["size"] > 0
            and re.fullmatch("sha256:[0-9a-f]{64}", value), f"Invalid uploaded asset {asset['name']}.")
    return value.removeprefix("sha256:")


def checksum_bytes(digests):
    return "".join(f"{digests[name]}  {name}\n" for name in sorted(digests)).encode("ascii")


def verified_assets(records):
    digests = {name: digest(asset) for name, asset in records.items() if name != CHECKSUMS}
    require(CHECKSUMS in records and digest(records[CHECKSUMS]) == hashlib.sha256(checksum_bytes(digests)).hexdigest(),
            "Release assets differ from SHA256SUMS.")
    return digests


def upload(tag, files):
    command("gh", "release", "upload", tag, *map(str, files), "--repo", REPOSITORY, "--clobber")


def stage_assets(release, local, directory):
    tag = release["tag_name"]
    records = asset_records(release["id"])
    require(records.keys() <= (local.keys() | {CHECKSUMS}), "Unexpected asset in the release.")
    if records.get(CHECKSUMS, {}).get("state") == "uploaded":
        require(records.keys() == local.keys() | {CHECKSUMS}, "Sealed release has missing assets.")
        return verified_assets(records)
    require(release["draft"], "Published release has no valid SHA256SUMS.")
    # Keep Python bytes stable for PyPI. Refresh changed desktop artifacts
    # together so an interrupted upload cannot retain a DMG or Setup with
    # an older embedded update key or mix a package with another signature.
    python_files = distribution_names(tag.removeprefix("v"))
    missing = {name: file for name, file in local.items()
               if records.get(name, {}).get("state") != "uploaded"
               or (name not in python_files and digest(records[name]) != file_hash(file))}
    if missing:
        upload(tag, missing.values())
    records = asset_records(release["id"])
    require(records.keys() - {CHECKSUMS} == local.keys(), "Draft is missing build artifacts.")
    digests = {name: digest(records[name]) for name in local}
    require(all(digests[name] == file_hash(file) for name, file in local.items()
                if name in missing or name not in python_files), "Upload digest mismatch.")
    marker = directory / CHECKSUMS
    marker.write_bytes(checksum_bytes(digests))
    upload(tag, [marker])
    return verified_assets(asset_records(release["id"]))


def pypi_files(version):
    try:
        with urlopen(f"https://pypi.org/pypi/chaathans/{version}/json", timeout=30) as response:
            data = json.load(response)
    except HTTPError as exc:
        if exc.code == 404:
            return {}
        raise
    return {row["filename"]: row["digests"]["sha256"] for row in data["urls"]}


def missing_distributions(version, digests):
    expected = {name: digests[name] for name in distribution_names(version)}
    published = pypi_files(version)
    require(all(expected.get(name) == value for name, value in published.items()),
            "PyPI already has different files for this version.")
    return expected.keys() - published.keys()


def prepare_python(tag, missing, digests, destination):
    destination.mkdir()
    for name in sorted(missing):
        command("gh", "release", "download", tag, "--pattern", name, "--dir", str(destination), "--repo", REPOSITORY)
        require(file_hash(destination / name) == digests[name], f"Downloaded {name} differs from the sealed release.")


def verify_mac_bundle(archive, public_key):
    """The next updater must trust the same key as the archive signing job."""
    with zipfile.ZipFile(archive) as bundle:
        prefix = "Chaathans.app/Contents/"
        plist = prefix + "Info.plist"
        helper = prefix + "Helpers/ChaathansUpdater"
        require(bundle.namelist().count(plist) == 1 and bundle.getinfo(plist).file_size <= 1024 * 1024,
                "Expected one Mac app Info.plist.")
        info = plistlib.loads(bundle.read(plist))
        require(info.get("SUPublicEDKey", "") == public_key, "Packaged Sparkle key differs from release configuration.")
        if public_key:
            require(bundle.namelist().count(helper) == 1 and bundle.getinfo(helper).file_size > 0
                    and bundle.getinfo(helper).external_attr >> 16 & 0o111,
                    "Signed Mac update needs an executable Sparkle helper.")


def verify_mac_archives(directory, version, *, sealed=None):
    key = os.getenv("CHAATHANS_SPARKLE_PUBLIC_KEY", "")
    for arch in ("arm64", "x64"):
        name = f"Chaathans-darwin-{arch}-{version}.zip"
        archive = directory / "incoming" / f"chaathans-native-macos-{arch}" / name
        if sealed is not None:
            # A retry can reuse a previously sealed draft with different bytes.
            names = [name, name + ".sig"] if key else [name]
            if any(file_hash(archive.with_name(n)) != sealed[n] for n in names):
                folder = directory / f"verified-mac-{arch}"
                folder.mkdir()
                for asset in names:
                    command("gh", "release", "download", f"v{version}", "--pattern", asset,
                            "--dir", str(folder), "--repo", REPOSITORY)
                    require(file_hash(folder / asset) == sealed[asset], "Downloaded Mac update differs from sealed draft.")
                archive = folder / name
        verify_mac_bundle(archive, key)
        if sealed is not None and key:
            command("node", "desktop/scripts/sign-mac-update.cjs", "verify", str(archive))


def verify_native_signatures(directory, version, local, sealed):
    # A sealed retry may legitimately reuse different installer bytes.
    # Verify the signed name and digest against the sealed release itself.
    for name, path in local.items():
        if not name.endswith((".AppImage.sig", ".nupkg.sig")):
            continue
        if file_hash(path) != sealed[name]:
            folder = directory / "verified-signatures"
            folder.mkdir(exist_ok=True)
            command("gh", "release", "download", f"v{version}", "--pattern", name,
                    "--dir", str(folder), "--repo", REPOSITORY)
            path = folder / name
            require(file_hash(path) == sealed[name], "Downloaded signature differs from sealed draft.")
        require(path.stat().st_size == 88, "Invalid update signature size.")
        command("node", "desktop/scripts/sign-mac-update.cjs", "verify-asset", str(path),
                sealed[name.removesuffix(".sig")])


def stage(version, sha):
    directory = Path(os.environ["RUNNER_TEMP"])
    tag = f"v{version}"
    local = inventory(directory / "incoming", version, sparkle=bool(os.getenv("CHAATHANS_SPARKLE_PUBLIC_KEY")))
    check_target(tag, sha, create=True)
    release = draft(tag, sha)
    digests = stage_assets(release, local, directory)
    verify_mac_archives(directory, version, sealed=digests)
    verify_native_signatures(directory, version, local, digests)
    output("sparkle_key_hash", update_key_hash())
    missing = missing_distributions(version, digests)
    if missing:
        prepare_python(tag, missing, digests, directory / "pypi-dist")
    output("pypi_needed", str(bool(missing)).lower())
    output("release_id", release["id"])
    output("checksums_sha256", hashlib.sha256(checksum_bytes(digests)).hexdigest())


def is_latest(version, candidates):
    return not any(
        not item["draft"] and not item["prerelease"]
        and re.fullmatch(f"v{VERSION}", item["tag_name"])
        and numbers(item["tag_name"][1:]) > numbers(version)
        for item in candidates
    )


def publish(version, sha, release_id, checksums_sha256):
    tag = f"v{version}"
    check_target(tag, sha)
    release = api(f"releases/{release_id}")
    verify_release(release, tag, sha)
    digests = verified_assets(asset_records(release_id))
    require(hashlib.sha256(checksum_bytes(digests)).hexdigest() == checksums_sha256,
            "Release contents changed after staging.")
    for attempt in range(8):
        if not missing_distributions(version, digests):
            break
        if attempt == 7:
            raise ValueError("PyPI has yet to report both sealed distributions. Retry this job.")
        time.sleep(10)
    if release["draft"]:
        latest = str(is_latest(version, releases())).lower()
        api(f"releases/{release_id}", "-X", "PATCH", "-F", "draft=false", "-f", f"make_latest={latest}")


def main():
    require(os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("GITHUB_EVENT_NAME") == "push"
            and os.environ.get("GITHUB_REPOSITORY") == REPOSITORY, "Expected the Chaathans push workflow.")
    mode = sys.argv[1]
    if mode == "candidate":
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
        result = candidate(event, os.environ["GITHUB_SHA"])
        output("eligible", str(bool(result)).lower())
        if result:
            output("version", result[0])
            output("source_sha", result[1])
        return
    version, sha = os.environ["RELEASE_VERSION"], os.environ["SOURCE_SHA"]
    require(re.fullmatch(VERSION, version) and re.fullmatch("[0-9a-f]{40}", sha), "Invalid release identity.")
    if mode == "verify-native":
        directory = Path(os.environ["RUNNER_TEMP"])
        verify_build_keys(directory / "incoming")
        verify_mac_archives(directory, version)
    elif mode == "stage":
        stage(version, sha)
    elif mode == "publish":
        require(update_key_hash() == os.environ["SPARKLE_KEY_HASH"], "Update key changed after staging.")
        release_id = os.environ["RELEASE_ID"]
        require(re.fullmatch("[1-9][0-9]*", release_id), "Invalid release ID.")
        publish(version, sha, release_id, os.environ["CHECKSUMS_SHA256"])
    else:
        raise ValueError("Unknown workflow step.")


if __name__ == "__main__":
    main()
