"""Build and verify an unsigned Windows x64 MSIX from the packaged Electron app."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
from xml.etree import ElementTree as ET

DESKTOP = Path(__file__).resolve().parents[1]
FOUNDATION = "http://schemas.microsoft.com/appx/manifest/foundation/windows10"
UAP = "http://schemas.microsoft.com/appx/manifest/uap/windows10"
RESCAP = "http://schemas.microsoft.com/appx/manifest/foundation/windows10/restrictedcapabilities"
ET.register_namespace("", FOUNDATION)
ET.register_namespace("uap", UAP)
ET.register_namespace("rescap", RESCAP)


def store_version(version):
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", version):
        raise ValueError("MSIX requires a stable three-part product version.")
    major, minor, patch = map(int, version.split("."))
    # The Store reserves the fourth field and disallows zero in the first.
    if max(major + 1, minor, patch) > 65535:
        raise ValueError("Product version exceeds the Windows package version range.")
    return f"{major + 1}.{minor}.{patch}.0"


def package_identity(env, store_required):
    fields = ("IDENTITY_NAME", "PUBLISHER", "PUBLISHER_DISPLAY_NAME")
    values = [env.get("CHAATHANS_MSIX_" + field, "").strip() for field in fields]
    if not any(values) and not store_required:
        return "Chaathans.Local", "CN=Chaathans Local", "Chaathans contributors", "local-unsigned"
    if not all(values):
        raise ValueError("Set CHAATHANS_MSIX_IDENTITY_NAME, CHAATHANS_MSIX_PUBLISHER and "
                         "CHAATHANS_MSIX_PUBLISHER_DISPLAY_NAME from Partner Center.")
    name, publisher, display = values
    if not re.fullmatch(r"[a-zA-Z0-9.-]{3,50}", name) or name.lower() == "chaathans.local":
        raise ValueError("Use the reserved Partner Center package identity name.")
    if not publisher.startswith("CN=") or not publisher[3:] or publisher == "CN=Chaathans Local":
        raise ValueError("Use the complete Partner Center publisher distinguished name.")
    return name, publisher, display, "store"


def write_manifest(destination, product, identity):
    name, publisher, display, _ = identity
    package = ET.Element(f"{{{FOUNDATION}}}Package", IgnorableNamespaces="uap rescap")
    ET.SubElement(package, "Identity", Name=name, Publisher=publisher,
                  Version=store_version(product["version"]), ProcessorArchitecture="x64")
    properties = ET.SubElement(package, "Properties")
    for element, value in (("DisplayName", product["productName"]), ("PublisherDisplayName", display),
                           ("Logo", r"Assets\StoreLogo.png")):
        ET.SubElement(properties, element).text = value
    dependencies = ET.SubElement(package, "Dependencies")
    ET.SubElement(dependencies, "TargetDeviceFamily", Name="Windows.Desktop",
                  MinVersion="10.0.19041.0", MaxVersionTested="10.0.26100.0")
    ET.SubElement(ET.SubElement(package, "Resources"), "Resource", Language="en-US")
    application = ET.SubElement(ET.SubElement(package, "Applications"), "Application", Id="Chaathans",
                                Executable=r"app\Chaathans.exe", EntryPoint="Windows.FullTrustApplication")
    ET.SubElement(application, f"{{{UAP}}}VisualElements", DisplayName=product["productName"],
                  Description=product["description"], BackgroundColor="transparent",
                  Square44x44Logo=r"Assets\Square44x44Logo.png", Square150x150Logo=r"Assets\Square150x150Logo.png")
    ET.SubElement(ET.SubElement(package, "Capabilities"), f"{{{RESCAP}}}Capability", Name="runFullTrust")
    ET.indent(package)
    ET.ElementTree(package).write(destination, encoding="utf-8", xml_declaration=True)


def x64_executable(path):
    with path.open("rb") as stream:
        if stream.read(2) == b"MZ":
            stream.seek(60)
            offset = stream.read(4)
            if len(offset) == 4:
                stream.seek(int.from_bytes(offset, "little"))
                if stream.read(6) == b"PE\0\0" + struct.pack("<H", 0x8664):
                    return
    raise ValueError(f"Expected a Windows x64 executable at {path}.")


def check_payload(app):
    resources = app / "resources"
    runtime = resources / "runtime"
    for path in (resources / "app.asar", resources / "LICENSE", runtime / "THIRD-PARTY-NOTICES.txt",
                 runtime / "agents/package.json"):
        if not path.is_file() or path.stat().st_size == 0:
            raise ValueError(f"Missing packaged file {path}. Build the Windows desktop app first.")
    if (resources / "LICENSE").read_bytes() != (DESKTOP.parent / "LICENSE").read_bytes():
        raise ValueError("The packaged product license differs from LICENSE.")
    x64_executable(app / "Chaathans.exe")
    x64_executable(runtime / "node.exe")
    portable_python = runtime / "python/python.exe"
    x64_executable(portable_python if portable_python.is_file() else runtime / "chaathans-service.exe")


def sdk_tool():
    for name in ("makeappx.exe", "makemsix"):
        found = shutil.which(name)
        if found:
            return Path(found)
    kits = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Windows Kits/10/bin"
    candidates = [path for path in kits.glob("*/x64/makeappx.exe")
                  if re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", path.parents[1].name)]
    if candidates:
        return max(candidates, key=lambda path: tuple(map(int, path.parents[1].name.split("."))))
    raise ValueError("Install the Windows SDK with MakeAppx.exe, or pass --tool pointing to Microsoft's makemsix.")


def verify_round_trip(layout, unpacked):
    for original in layout.rglob("*"):
        if original.is_file():
            relative = original.relative_to(layout)
            restored = unpacked / relative
            if not restored.is_file():
                raise ValueError(f"MSIX verification failed for {relative}.")
            with original.open("rb") as before, restored.open("rb") as after:
                matches = hashlib.file_digest(before, "sha256").digest() == hashlib.file_digest(after, "sha256").digest()
            if not matches:
                raise ValueError(f"MSIX verification failed for {relative}.")


def build(app, output, tool, product, identity):
    if output.is_relative_to(app):
        raise ValueError("The MSIX output directory must be outside the packaged app.")
    check_payload(app)
    output.mkdir(parents=True, exist_ok=True)
    final = output / f"Chaathans-{product['version']}-win-x64-{identity[3]}.msix"
    # Keep the final rename on the destination volume. Failed builds leave an existing package intact.
    with tempfile.TemporaryDirectory(dir=output) as temporary, tempfile.TemporaryDirectory() as work:
        work = Path(work)
        layout, unpacked = work / "layout", work / "unpacked"
        pending = Path(temporary) / final.name
        shutil.copytree(app, layout / "app")
        shutil.copytree(DESKTOP / "assets/msix", layout / "Assets")
        write_manifest(layout / "AppxManifest.xml", product, identity)
        if tool.name.lower() == "makeappx.exe":
            subprocess.run([tool, "pack", "/d", layout, "/p", pending, "/o"], check=True)
            subprocess.run([tool, "unpack", "/p", pending, "/d", unpacked, "/o"], check=True)
        elif tool.stem.lower() == "makemsix":
            subprocess.run([tool, "pack", "-d", layout, "-p", pending], check=True)
            subprocess.run([tool, "unpack", "-p", pending, "-d", unpacked, "-ss"], check=True)
        else:
            raise ValueError(f"Unsupported MSIX SDK tool: {tool}")
        verify_round_trip(layout, unpacked)
        pending.replace(final)
    return final


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-dir", type=Path, default=DESKTOP / "out/Chaathans-win32-x64")
    parser.add_argument("--output-dir", type=Path, default=DESKTOP / "out/make/msix/x64")
    parser.add_argument("--tool", type=Path, help="Path to MakeAppx.exe or makemsix.")
    parser.add_argument("--store", action="store_true", help="Require a Partner Center package identity.")
    args = parser.parse_args()
    product = json.loads((DESKTOP / "package.json").read_text(encoding="utf-8"))
    identity = package_identity(os.environ, args.store)
    result = build(args.app_dir.resolve(), args.output_dir.resolve(), args.tool or sdk_tool(), product, identity)
    print(f"Verified unsigned Windows package {result}")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from error
