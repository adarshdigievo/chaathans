"""Exercise the MSIX version, Partner Center identity, runtime and package checks."""
import importlib.util
import os
from pathlib import Path
import struct
import tempfile
import unittest
from xml.etree import ElementTree as ET

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/windows-msix.py"
spec = importlib.util.spec_from_file_location("windows_msix", SCRIPT)
msix = importlib.util.module_from_spec(spec)
spec.loader.exec_module(msix)


class WindowsMsixTests(unittest.TestCase):
    def test_windows_versions_stay_ordered_across_first_major_release(self):
        versions = ["0.0.0", "0.1.0", "0.1.1", "0.65535.65535", "1.0.0", "65534.65535.65535"]
        numbers = [tuple(map(int, msix.store_version(v).split("."))) for v in versions]
        self.assertEqual(numbers, sorted(set(numbers)))
        self.assertEqual(numbers[1], (1, 1, 0, 0))
        for version in ["1.0.0-rc1", "00.1.0", "1.0", "65535.0.0", "1.65536.0", "1.0.65536"]:
            with self.subTest(version=version), self.assertRaises(ValueError):
                msix.store_version(version)

    def test_store_build_cannot_use_missing_partial_or_local_identity(self):
        env = {"CHAATHANS_MSIX_IDENTITY_NAME": "Reserved.Test", "CHAATHANS_MSIX_PUBLISHER": "CN=Test",
               "CHAATHANS_MSIX_PUBLISHER_DISPLAY_NAME": "A & B"}
        self.assertEqual(msix.package_identity(env, True), ("Reserved.Test", "CN=Test", "A & B", "store"))
        self.assertEqual(msix.package_identity({}, False)[3], "local-unsigned")
        with self.assertRaises(ValueError):
            msix.package_identity({}, True)
        for key in env:
            with self.subTest(key=key), self.assertRaises(ValueError):
                msix.package_identity({**env, key: ""}, False)
        for key, value in (("IDENTITY_NAME", "Chaathans.Local"), ("PUBLISHER", "CN=Chaathans Local"),
                           ("IDENTITY_NAME", "spaces here"), ("PUBLISHER", "Test")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                msix.package_identity({**env, "CHAATHANS_MSIX_" + key: value}, True)

    def test_manifest_identifies_the_full_trust_app_and_resolves_each_logo(self):
        product = {"productName": "Chaathans", "version": "0.1.0", "description": "Chats & watches"}
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / "AppxManifest.xml"
            msix.write_manifest(manifest, product, ("Test.App", "CN=A & B", "A & B", "store"))
            root = ET.parse(manifest)
        ns = {"w": msix.FOUNDATION, "u": msix.UAP, "r": msix.RESCAP}
        identity = root.find("w:Identity", ns)
        self.assertEqual(identity.attrib, {"Name": "Test.App", "Publisher": "CN=A & B", "Version": "1.1.0.0",
                                           "ProcessorArchitecture": "x64"})
        self.assertEqual(root.findtext("w:Properties/w:PublisherDisplayName", namespaces=ns), "A & B")
        app = root.find("w:Applications/w:Application", ns)
        self.assertEqual(app.get("Executable"), r"app\Chaathans.exe")
        self.assertEqual(app.get("EntryPoint"), "Windows.FullTrustApplication")
        self.assertEqual(root.find("w:Capabilities/r:Capability", ns).get("Name"), "runFullTrust")
        visuals = app.find("u:VisualElements", ns)
        logos = [(root.findtext("w:Properties/w:Logo", namespaces=ns), 50),
                 (visuals.get("Square44x44Logo"), 44), (visuals.get("Square150x150Logo"), 150)]
        for entry, size in logos:
            directory, name = entry.split("\\")
            self.assertEqual(directory, "Assets")
            png = (msix.DESKTOP / "assets/msix" / name).read_bytes()
            self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
            self.assertEqual(struct.unpack(">II", png[16:24]), (size, size))

    def test_runtime_validation_rejects_wrong_architectures_and_truncated_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            exe = Path(directory) / "Chaathans.exe"
            header = b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0"
            for contents in (b"MZ", b"# not a PE", header + b"\x64\xaa"):
                exe.write_bytes(contents)
                with self.assertRaises(ValueError):
                    msix.x64_executable(exe)
            exe.write_bytes(header + b"\x64\x86")
            msix.x64_executable(exe)

    def test_round_trip_rejects_missing_files_and_same_length_corruption(self):
        with tempfile.TemporaryDirectory() as directory:
            layout, unpacked = Path(directory) / "layout", Path(directory) / "unpacked"
            layout.mkdir()
            unpacked.mkdir()
            (layout / "runtime").write_bytes(b"original")
            with self.assertRaisesRegex(ValueError, "runtime"):
                msix.verify_round_trip(layout, unpacked)
            (unpacked / "runtime").write_bytes(b"modified")
            timestamp = (unpacked / "runtime").stat().st_mtime_ns
            with self.assertRaisesRegex(ValueError, "runtime"):
                msix.verify_round_trip(layout, unpacked)
            (unpacked / "runtime").write_bytes(b"original")
            os.utime(unpacked / "runtime", ns=(timestamp, timestamp))
            msix.verify_round_trip(layout, unpacked)

    def test_native_and_portable_payloads_must_include_backend_and_notices(self):
        with tempfile.TemporaryDirectory() as directory:
            app = Path(directory)
            resources = app / "resources"
            runtime = resources / "runtime"
            (runtime / "agents").mkdir(parents=True)
            (runtime / "agents/package.json").write_bytes(b"{}")
            (resources / "app.asar").write_bytes(b"app")
            (resources / "LICENSE").write_bytes((msix.DESKTOP.parent / "LICENSE").read_bytes())
            (runtime / "THIRD-PARTY-NOTICES.txt").write_bytes(b"notices")
            exe = b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0\x64\x86"
            (app / "Chaathans.exe").write_bytes(exe)
            (runtime / "node.exe").write_bytes(exe)
            with self.assertRaises(FileNotFoundError):
                msix.check_payload(app)
            service = runtime / "chaathans-service.exe"
            service.write_bytes(exe)
            msix.check_payload(app)
            (runtime / "python").mkdir()
            service.rename(runtime / "python/python.exe")
            msix.check_payload(app)
            (resources / "LICENSE").write_bytes(b"wrong")
            with self.assertRaisesRegex(ValueError, "license"):
                msix.check_payload(app)
            (runtime / "THIRD-PARTY-NOTICES.txt").unlink()
            with self.assertRaisesRegex(ValueError, "THIRD-PARTY-NOTICES"):
                msix.check_payload(app)


if __name__ == "__main__":
    unittest.main()
