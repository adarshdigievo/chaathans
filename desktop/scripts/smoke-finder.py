"""Exercise Finder's macOS LaunchServices path with a disposable installed copy."""
import argparse
import subprocess
import tempfile
import time
from pathlib import Path

APPKIT = """
ObjC.import("AppKit");
function run(args) {
  const candidates=$.NSRunningApplication.runningApplicationsWithBundleIdentifier("dev.chaathans.desktop");
  for(let i=0;i<candidates.count;i++){
    const app=candidates.objectAtIndex(i);
    if(ObjC.unwrap(app.bundleURL.path)!==args[0])continue;
    if(args[1]==="quit") app.terminate;
    return ObjC.unwrap(app.localizedName)+" "+app.processIdentifier;
  }
  return "";
}
"""


def current(bundle, action="inspect"):
    return subprocess.check_output(
        ["/usr/bin/osascript", "-l", "JavaScript", "-e", APPKIT, str(bundle), action], text=True
    ).strip()


def wait_for(check, description):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if result := check():
            return result
        time.sleep(0.2)
    raise RuntimeError(description)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    source = parser.parse_args().bundle.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="Chaathans Finder QA ") as temp:
        base = Path(temp).resolve()
        app = base / "Applications" / "Chaathans.app"
        data = base / "Disposable workspace"
        app.parent.mkdir()
        subprocess.run(["/usr/bin/ditto", str(source), str(app)], check=True)
        subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)], check=True)
        subprocess.run(["/usr/bin/open", "-n", "-g", "--env", "CHAATHANS_AGENT_UPDATE_CHECKS=0", "--env", f"CHAATHANS_DATA_DIR={data}", str(app)], check=True)
        try:
            identity = wait_for(lambda: current(app), "Launch Services did not register the disposable application.")
            assert identity.startswith("Chaathans "), identity
            wait_for(lambda: (data / "workspace.sqlite3").is_file(), "The installed copy did not start its local service.")
        finally:
            current(app, "quit")
            wait_for(lambda: not current(app), "The disposable application did not quit.")
        print(f"Launch Services opened Chaathans ({identity.split()[-1]}) in the disposable Applications folder, started the local service and quit.")


if __name__ == "__main__":
    main()
