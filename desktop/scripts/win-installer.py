"""Create a current-user Windows setup program from a portable x64 build."""
import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

if os.environ.get("CHAATHANS_PUBLIC_BUILD") == "1" or os.environ.get("CHAATHANS_RELEASE_CHANNEL"):
    raise SystemExit("Use native Windows Forge to build a signed release. The portable and NSIS builders produce local packages.")

desktop = Path(__file__).resolve().parents[1]
package = json.loads((desktop / "package.json").read_text())
version = package["version"]
publisher = package["author"]
homepage = package["homepage"]
copyright_notice = package["copyright"]
parser = argparse.ArgumentParser()
parser.add_argument("--app", type=Path, default=desktop / "out/Chaathans-win32-x64")
parser.add_argument("--output", type=Path, default=desktop / "out/make/nsis/x64" / f"Chaathans-{version}-win-x64-Setup.exe")
args = parser.parse_args()
app = args.app.resolve()
result = args.output.resolve()
if not (app / "Chaathans.exe").is_file() or not (app / "resources/runtime/python/python.exe").is_file():
    raise SystemExit("Build the Windows portable package before running this installer step.")
result.parent.mkdir(parents=True, exist_ok=True)


def quote(path):
    return '"' + str(path).replace("$", "$$").replace('"', '$\\"') + '"'


with tempfile.TemporaryDirectory(prefix="Chaathans NSIS ") as temp:
    build = Path(temp)
    manifest = build / "uninstall-files.nsh"
    files = sorted(app.rglob("*"), key=lambda p: (len(p.parts), p.as_posix()), reverse=True)
    with manifest.open("w", encoding="utf-8") as output:
        for item in files:
            relative = str(item.relative_to(app)).replace("/", "\\")
            name = quote(relative)[1:-1]
            action = "RMDir" if item.is_dir() else "Delete"
            output.write(f'{action} "$INSTDIR\\{name}"\n')
    script = build / "installer.nsi"
    script.write_text(f"""Unicode true
!include "MUI2.nsh"
!include "x64.nsh"
BrandingText "Chaathans {version}"
Name "Chaathans"
Caption "Chaathans {version} Setup"
OutFile {quote(result)}
InstallDir "$LOCALAPPDATA\\Programs\\Chaathans"
RequestExecutionLevel user
SetCompressor zlib
!define MUI_ICON {quote(desktop / 'assets/chaathans.ico')}
!define MUI_UNICON {quote(desktop / 'assets/chaathans.ico')}
VIProductVersion "{version}.0"
VIAddVersionKey /LANG=1033 "ProductName" "Chaathans"
VIAddVersionKey /LANG=1033 "FileDescription" "Chaathans Setup"
VIAddVersionKey /LANG=1033 "FileVersion" "{version}"
VIAddVersionKey /LANG=1033 "ProductVersion" "{version}"
VIAddVersionKey /LANG=1033 "CompanyName" {quote(publisher)}
VIAddVersionKey /LANG=1033 "LegalCopyright" {quote(copyright_notice)}
VIAddVersionKey /LANG=1033 "InternalName" "Chaathans Setup"
VIAddVersionKey /LANG=1033 "OriginalFilename" "Chaathans-{version}-win-x64-Setup.exe"
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"
!include {quote(desktop / "scripts/windows-shortcut.nsh")}
Function .onInit
  ${{IfNot}} ${{RunningX64}}
    MessageBox MB_ICONSTOP "This package needs 64-bit Windows."
    Abort
  ${{EndIf}}
FunctionEnd
Section "Chaathans"
  SetShellVarContext current
  SetRegView 64
  SetOutPath "$INSTDIR"
  File /r {quote(str(app) + '/*')}
  WriteUninstaller "$INSTDIR\\Uninstall.exe"
  CreateShortcut "$SMPROGRAMS\\Chaathans.lnk" "$INSTDIR\\Chaathans.exe" "" "$INSTDIR\\Chaathans.exe" 0 SW_SHOWNORMAL "" {quote(package["description"])}
  Call SetShortcutIdentity
  WriteRegStr HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\ChaathansPortable" "DisplayName" "Chaathans"
  WriteRegStr HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\ChaathansPortable" "DisplayVersion" "{version}"
  WriteRegStr HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\ChaathansPortable" "Publisher" {quote(publisher)}
  WriteRegStr HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\ChaathansPortable" "URLInfoAbout" {quote(homepage)}
  WriteRegStr HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\ChaathansPortable" "HelpLink" {quote(package["bugs"]["url"])}
  WriteRegStr HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\ChaathansPortable" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\ChaathansPortable" "DisplayIcon" "$INSTDIR\\Chaathans.exe"
  WriteRegStr HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\ChaathansPortable" "UninstallString" '$\\"$INSTDIR\\Uninstall.exe$\\"'
SectionEnd
Section "Uninstall"
  SetShellVarContext current
  SetRegView 64
  !include {quote(manifest)}
  Delete "$SMPROGRAMS\\Chaathans.lnk"
  Delete "$INSTDIR\\Uninstall.exe"
  RMDir "$INSTDIR"
  DeleteRegKey HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\ChaathansPortable"
SectionEnd
""", encoding="utf-8-sig")
    subprocess.run(["makensis", "-V2", str(script)], check=True)
print(result)
