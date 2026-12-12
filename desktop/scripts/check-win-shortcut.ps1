# Run after installing the per-user NSIS package on a Windows test account.
$ErrorActionPreference = "Stop"
$metadata = Get-Content -LiteralPath "$PSScriptRoot/../package.json" -Raw | ConvertFrom-Json
$entry = Get-ItemProperty "HKCU:/Software/Microsoft/Windows/CurrentVersion/Uninstall/ChaathansPortable"
if ($entry.Publisher -ne $metadata.author -or $entry.DisplayVersion -ne $metadata.version -or $entry.URLInfoAbout -ne $metadata.homepage) {
    throw "Installed application registration differs from the package metadata."
}
$programs = [Environment]::GetFolderPath("Programs")
$link = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $programs "Chaathans.lnk"))
$exe = Join-Path $entry.InstallLocation "Chaathans.exe"
if ($link.TargetPath -ne $exe -or $link.IconLocation -notmatch ([regex]::Escape($exe) + ",\s*0$") -or $link.Description -ne $metadata.description) {
    throw "Installed Start menu shortcut has an unexpected target, icon, or description."
}
$item = (New-Object -ComObject Shell.Application).Namespace($programs).ParseName("Chaathans.lnk")
if ($item.ExtendedProperty("System.AppUserModel.ID") -cne "dev.chaathans.desktop") {
    throw "The taskbar and Start menu shortcut use different identities."
}
Write-Output "Verified the installed Chaathans entry, launch target, icon, description and taskbar identity."
