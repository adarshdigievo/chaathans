"""Exercise release decisions and retries without credentials or a remote repository."""

from hashlib import sha256
import importlib.util
import os
import plistlib
import zipfile
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("release", Path(__file__).resolve().parents[1] / "scripts/release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)

SHA = "a" * 40
BEFORE = "b" * 40
VERSION = "1.10.0"
TAG = f"v{VERSION}"


def manifest(version):
    return f'[project]\nname = "chaathans"\nversion = "{version}"'


class CandidateTests(unittest.TestCase):
    def decide(self, ref="refs/heads/main", *, before="1.9.0", on_main=True, **event):
        def git(cmd, operation, *args):
            self.assertEqual(cmd, "git")
            if operation == "merge-base":
                if not on_main:
                    raise subprocess.CalledProcessError(1, args)
                return ""
            if operation == "show":
                return manifest(before if args[0].startswith(BEFORE) else VERSION)
            if operation == "rev-parse":
                return SHA
            if operation == "ls-tree":
                return "pyproject.toml" if before else ""
            self.fail(f"Unexpected git command: {operation} {args}")

        payload = {"ref": ref, "before": BEFORE, "created": False, "deleted": False, "forced": False, **event}
        with patch.object(release, "command", side_effect=git):
            return release.candidate(payload, SHA)

    def test_initial_upload_version_introduction_and_ordinary_commits_skip(self):
        self.assertIsNone(self.decide(created=True))
        self.assertIsNone(self.decide(before=None))
        self.assertIsNone(self.decide(before=VERSION))

    def test_release_an_increase_or_an_explicit_tag_on_main(self):
        self.assertEqual(self.decide(), (VERSION, SHA))
        self.assertEqual(self.decide(f"refs/tags/{TAG}", created=True), (VERSION, SHA))

    def test_refuse_a_downgrade_force_push_or_mismatched_tag(self):
        with self.assertRaisesRegex(ValueError, "decreased"):
            self.decide(before="2.0.0")
        with self.assertRaisesRegex(ValueError, "forced push"):
            self.decide(forced=True)
        with self.assertRaisesRegex(ValueError, "Tag must match"):
            self.decide("refs/tags/v1.9.0")

    def test_tag_off_main_fails_ancestry_check(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.decide(f"refs/tags/{TAG}", on_main=False)

    def test_annotated_tags_are_peeled_and_cannot_be_retargeted(self):
        annotated = {"type": "tag", "sha": BEFORE}
        ref = {"ref": f"refs/tags/{TAG}", "object": annotated}
        with patch.object(release, "api", side_effect=[{"status": "ahead"}, [ref], {"object": {"type": "commit", "sha": SHA}}]):
            release.check_target(TAG, SHA)
        with patch.object(release, "api", side_effect=[{"status": "ahead"}, [ref], {"object": {"type": "commit", "sha": BEFORE}}]):
            with self.assertRaisesRegex(ValueError, "another commit"):
                release.check_target(TAG, SHA, create=True)

    def test_release_seals_its_source_and_refuses_an_unrelated_existing_draft(self):
        def create(path, *args):
            self.assertEqual(path, "releases")
            body = next(field[5:] for field in args if field.startswith("body="))
            return {"body": body, "tag_name": TAG, "prerelease": False}

        with patch.object(release, "releases", return_value=[]), patch.object(release, "api", side_effect=create):
            draft = release.draft(TAG, SHA)
        release.verify_release(draft, TAG, SHA)
        with patch.object(release, "releases", return_value=[draft]), patch.object(release, "api") as api:
            with self.assertRaisesRegex(ValueError, "source commit"):
                release.draft(TAG, BEFORE)
            api.assert_not_called()


class ArtifactsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        prefix = f"Chaathans-{VERSION}"
        self.sdist = f"chaathans-{VERSION}.tar.gz"
        self.wheel = f"chaathans-{VERSION}-py3-none-any.whl"
        groups = {
            "chaathans-python": [self.sdist, self.wheel],
            "chaathans-native-macos-arm64": [f"{prefix}-arm64.dmg", f"Chaathans-darwin-arm64-{VERSION}.zip"],
            "chaathans-native-macos-x64": [f"{prefix}-x64.dmg", f"Chaathans-darwin-x64-{VERSION}.zip"],
            "chaathans-native-windows-x64": [
                f"{prefix} Setup.exe", f"{prefix}-full.nupkg", f"{prefix}-win-x64-local-unsigned.msix"],
        }
        for arch, deb_arch in (("x64", "amd64"), ("arm64", "arm64")):
            groups[f"chaathans-native-linux-{arch}"] = [
                f"{prefix}-{arch}.AppImage", f"chaathans_{VERSION}_{deb_arch}.deb", f"Chaathans-linux-{arch}-{VERSION}.zip"]
        self.incoming = self.root / "incoming"
        for group, files in groups.items():
            folder = self.incoming / group
            folder.mkdir(parents=True)
            if group.startswith("chaathans-native-"):
                (folder / "update-key.sha256").write_text(release.update_key_hash(), encoding="ascii")
            for filename in files:
                (folder / filename).write_bytes(filename.encode())
        self.release = {"tag_name": TAG, "draft": True, "id": 17, "body": f"<!-- chaathans-source {SHA} -->",
                        "prerelease": False}
        self.remote = {}

    def records(self, _release_id):
        return {name: {"name": name, "size": len(data), "state": "uploaded", "digest": "sha256:" + sha256(data).hexdigest()}
                for name, data in self.remote.items()}

    def upload(self, tag, files):
        self.assertEqual(tag, TAG)
        for file in files:
            self.remote[file.name] = file.read_bytes()

    def test_reject_extra_file_and_missing_platform_artifact(self):
        local = release.inventory(self.incoming, VERSION)
        self.assertEqual(len(local), 15)
        self.assertIn(f"Chaathans-{VERSION}-x64.dmg", local)
        self.assertIn(f"Chaathans-{VERSION}-win-x64-Setup.exe", local)
        self.assertIn(f"Chaathans-{VERSION}-full.nupkg", local)
        extra = self.incoming / "chaathans-python" / "unrelated.whl"
        extra.write_bytes(b"not built for this release")
        with self.assertRaisesRegex(ValueError, "Unexpected asset"):
            release.inventory(self.incoming, VERSION)
        extra.unlink()
        local[f"Chaathans-{VERSION}-arm64.dmg"].unlink()
        with self.assertRaisesRegex(ValueError, "Missing assets"):
            release.inventory(self.incoming, VERSION)

    def test_mixed_build_keys_fail_before_sealing_and_markers_stay_private(self):
        local = release.inventory(self.incoming, VERSION)
        self.assertNotIn("update-key.sha256", local)
        for target in ("windows-x64", "linux-x64", "linux-arm64", "macos-arm64", "macos-x64"):
            marker = self.incoming / f"chaathans-native-{target}" / "update-key.sha256"
            marker.write_text(sha256(b"previous-key").hexdigest(), encoding="ascii")
            with self.assertRaisesRegex(ValueError, target):
                release.inventory(self.incoming, VERSION)
            marker.write_text(release.update_key_hash(), encoding="ascii")
        marker.unlink()
        with self.assertRaisesRegex(ValueError, "Rebuild all"):
            release.verify_build_keys(self.incoming)

    def test_mac_signing_checks_packaged_key_and_reused_archive(self):
        key = "configured-key"
        def bundle(arch, embedded, helper=True):
            name = f"Chaathans-darwin-{arch}-{VERSION}.zip"
            path = self.incoming / f"chaathans-native-macos-{arch}" / name
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("Chaathans.app/Contents/Info.plist", plistlib.dumps({"SUPublicEDKey": embedded}))
                if helper:
                    program = zipfile.ZipInfo("Chaathans.app/Contents/Helpers/ChaathansUpdater")
                    program.external_attr = 0o100755 << 16
                    archive.writestr(program, b"updater")
            return path

        with patch.dict(os.environ, CHAATHANS_SPARKLE_PUBLIC_KEY=key):
            arm = bundle("arm64", "old-key")
            old = arm.read_bytes()
            bundle("x64", key)
            with self.assertRaisesRegex(ValueError, "differs"):
                release.verify_mac_archives(self.root, VERSION)
            bundle("arm64", key, helper=False)
            with self.assertRaisesRegex(ValueError, "helper"):
                release.verify_mac_archives(self.root, VERSION)
            bundle("arm64", key)
            release.verify_mac_archives(self.root, VERSION)
            sealed = {arm.name: sha256(old).hexdigest(), arm.name + ".sig": sha256(b"sig").hexdigest()}
            def download(*args):
                name = args[args.index("--pattern") + 1]
                (Path(args[args.index("--dir") + 1]) / name).write_bytes(old if name == arm.name else b"sig")
            with patch.object(release, "command", download), self.assertRaisesRegex(ValueError, "differs"):
                release.verify_mac_archives(self.root, VERSION, sealed=sealed)

    def test_signed_mac_archives_are_required_and_paired_on_retries(self):
        with self.assertRaisesRegex(ValueError, "Missing assets"):
            release.inventory(self.incoming, VERSION, sparkle=True)
        for arch in ("x64", "arm64"):
            folder = self.incoming / f"chaathans-native-macos-{arch}"
            (folder / f"Chaathans-darwin-{arch}-{VERSION}.zip.sig").write_bytes(arch.encode())
            folder = self.incoming / f"chaathans-native-linux-{arch}"
            (folder / f"Chaathans-{VERSION}-{arch}.AppImage.sig").write_bytes(b"x" * 88)
        folder = self.incoming / "chaathans-native-windows-x64"
        (folder / f"Chaathans-{VERSION}-full.nupkg.sig").write_bytes(b"y" * 88)
        self.remote[f"Chaathans-{VERSION}-x64.dmg"] = b"old embedded key"
        self.remote[f"Chaathans-{VERSION}-win-x64-Setup.exe"] = b"stale installer"
        self.remote[f"Chaathans-{VERSION}-arm64.AppImage.sig"] = b"stale signature"
        local = release.inventory(self.incoming, VERSION, sparkle=True)
        self.remote[f"Chaathans-darwin-x64-{VERSION}.zip"] = b"previous build"
        self.remote[f"Chaathans-darwin-arm64-{VERSION}.zip.sig"] = b"stale signature"
        with patch.object(release, "asset_records", self.records), patch.object(release, "upload", self.upload):
            digests = release.stage_assets(self.release, local, self.root)
        for name, file in local.items():
            self.assertEqual(digests[name], release.file_hash(file))

    def test_reused_windows_signature_must_match_sealed_package_and_key(self):
        package = f"Chaathans-{VERSION}-full.nupkg"
        name = package + ".sig"
        signature = self.root / name
        signature.write_bytes(b"y" * 88)
        sealed = {name: sha256(b"x" * 88).hexdigest(), package: sha256(b"sealed package").hexdigest()}

        def download(*args):
            if args[0] == "gh":
                (Path(args[args.index("--dir") + 1]) / name).write_bytes(b"x" * 88)

        with patch.object(release, "command", side_effect=download) as command:
            release.verify_native_signatures(self.root, VERSION, {name: signature}, sealed)
            command.assert_called_with("node", "desktop/scripts/sign-mac-update.cjs", "verify-asset",
                                       str(self.root / "verified-signatures" / name), sealed[package])

    def test_store_identity_msix_and_stale_version(self):
        msix, = (self.incoming / "chaathans-native-windows-x64").glob("*.msix")
        store = msix.rename(msix.with_name(msix.name.replace("local-unsigned", "store")))
        self.assertIn(store.name, release.inventory(self.incoming, VERSION))
        store.rename(store.with_name(store.name.replace(VERSION, "1.9.0")))
        with self.assertRaisesRegex(ValueError, "Unrecognized MSIX"):
            release.inventory(self.incoming, VERSION)

    def test_retries_reuse_uploaded_bytes_for_installers_and_pypi(self):
        local = release.inventory(self.incoming, VERSION)
        first_wheel = local[self.wheel].read_bytes()
        self.remote[self.wheel] = first_wheel
        local[self.wheel].write_bytes(b"different retry build")
        with patch.object(release, "asset_records", self.records), patch.object(release, "upload", self.upload):
            digests = release.stage_assets(self.release, local, self.root)
        self.assertEqual(digests[self.wheel], sha256(first_wheel).hexdigest())
        self.assertEqual(set(self.remote), set(local) | {release.CHECKSUMS})
        for file in local.values():
            file.write_bytes(b"another build")
        with patch.object(release, "asset_records", self.records), patch.object(release, "upload") as upload:
            self.assertEqual(release.stage_assets(self.release, local, self.root), digests)
            upload.assert_not_called()
        with patch.object(release, "pypi_files", return_value={self.sdist: digests[self.sdist]}):
            missing = release.missing_distributions(VERSION, digests)
        self.assertEqual(missing, {self.wheel})

        def download(*args):
            name = args[args.index("--pattern") + 1]
            (Path(args[args.index("--dir") + 1]) / name).write_bytes(self.remote[name])

        directory = self.root / "pypi"
        with patch.object(release, "command", side_effect=download):
            release.prepare_python(TAG, missing, digests, directory)
        self.assertEqual([p.name for p in directory.iterdir()], [self.wheel])
        self.assertEqual((directory / self.wheel).read_bytes(), first_wheel)

    def test_refuse_conflicting_pypi_and_tampered_sealed_release(self):
        local = release.inventory(self.incoming, VERSION)
        with patch.object(release, "asset_records", self.records), patch.object(release, "upload", self.upload):
            digests = release.stage_assets(self.release, local, self.root)
            with patch.object(release, "pypi_files", return_value={self.wheel: "invalid"}):
                with self.assertRaisesRegex(ValueError, "different files"):
                    release.missing_distributions(VERSION, digests)
            self.remote[self.wheel] = b"modified"
            with self.assertRaisesRegex(ValueError, "differ from SHA256SUMS"):
                release.stage_assets(self.release, local, self.root)

    def test_publication_checks_original_seal_and_keeps_newer_release_latest(self):
        local = release.inventory(self.incoming, VERSION)
        with patch.object(release, "asset_records", self.records), patch.object(release, "upload", self.upload):
            digests = release.stage_assets(self.release, local, self.root)
        original_seal = sha256(self.remote[release.CHECKSUMS]).hexdigest()
        published = {name: digests[name] for name in release.distribution_names(VERSION)}
        newer = {"draft": False, "prerelease": False, "tag_name": "v1.11.0"}
        with (patch.object(release, "asset_records", self.records),
              patch.object(release, "pypi_files", return_value=published),
              patch.object(release, "releases", return_value=[newer]),
              patch.object(release, "check_target"),
              patch.object(release, "api", return_value=self.release) as api):
            with self.assertRaisesRegex(ValueError, "changed after staging"):
                release.publish(VERSION, SHA, 17, "wrong seal")
            release.publish(VERSION, SHA, 17, original_seal)
            api.assert_called_with("releases/17", "-X", "PATCH", "-F", "draft=false", "-f", "make_latest=false")
            self.release["draft"] = False
            api.reset_mock()
            release.publish(VERSION, SHA, 17, original_seal)
            self.assertEqual(api.call_count, 1)

    def test_missing_python_file_never_publishes_github_release(self):
        local = release.inventory(self.incoming, VERSION)
        with patch.object(release, "asset_records", self.records), patch.object(release, "upload", self.upload):
            digests = release.stage_assets(self.release, local, self.root)
        checksum = sha256(self.remote[release.CHECKSUMS]).hexdigest()
        with (patch.object(release, "asset_records", self.records),
              patch.object(release, "pypi_files", return_value={self.wheel: digests[self.wheel]}),
              patch.object(release.time, "sleep"),
              patch.object(release, "check_target"),
              patch.object(release, "api", return_value=self.release) as api):
            with self.assertRaisesRegex(ValueError, "both sealed distributions"):
                release.publish(VERSION, SHA, 17, checksum)
            api.assert_called_once_with("releases/17")


if __name__ == "__main__":
    unittest.main()
