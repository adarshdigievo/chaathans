"""Native packages must match the Python release before any installer is made."""
import json
from pathlib import Path
import runpy
import shutil

import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
check = runpy.run_path(str(ROOT / "desktop/scripts/check-release-metadata.py"))["check"]


class MetadataGuardTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tree = Path(directory.name)
        for filename in ("LICENSE", "pyproject.toml", "desktop/package.json",
                         "desktop/package-lock.json", "desktop/app/release.json"):
            target = self.tree / filename
            target.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(ROOT / filename, target)

    def test_rejects_old_lockfile_version(self):
        self.assertEqual(check(self.tree), check(ROOT))
        lock_path = self.tree / "desktop/package-lock.json"
        lock = json.loads(lock_path.read_bytes())
        lock["packages"][""]["version"] = "99.0.0"
        lock_path.write_text(json.dumps(lock), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Release versions differ"):
            check(self.tree)

    def test_rejects_enabled_source_feed(self):
        channel = self.tree / "desktop/app/release.json"
        channel.write_text('{"manifest":"https://example.test/feed.json","publicKey":null}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "source release channel disabled"):
            check(self.tree)

    def test_rejects_missing_product_copyright(self):
        (self.tree / "LICENSE").write_text("Electron contributors", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "copyright"):
            check(self.tree)


if __name__ == "__main__":
    unittest.main()
