from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class WorkspaceBuildHook(BuildHookInterface):
    def initialize(self, version, build_data):
        if version == "editable":
            return
        helper = Path(self.root) / "src/chaathans/mac_vm/chaathans-vm"
        if not helper.is_file():
            raise RuntimeError("Build the Mac review helper on macOS with sh src/chaathans/mac_vm/build.sh.")
        web = Path(self.root) / "src/chaathans/web"
        if not all((web / name).is_file() for name in ("index.html", "licenses/frontend.txt")) or not any(
            (web / "assets").glob("index-*.js")
        ):
            raise RuntimeError("Build the workspace first: npm ci --prefix ui && npm run build --prefix ui")
