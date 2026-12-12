#Requires -RunAsAdministrator
param([Parameter(Mandatory)][string]$Package)
$ErrorActionPreference = 'Stop'
$packageFile = (Get-Item -LiteralPath $Package).FullName
$originalHash = (Get-FileHash -LiteralPath $packageFile).Hash
Add-Type -AssemblyName System.IO.Compression.FileSystem
$archive = [IO.Compression.ZipFile]::OpenRead($packageFile)
try {
    if ($archive.GetEntry('AppxSignature.p7x')) { throw 'Expected the unsigned build artifact.' }
    $reader = New-Object IO.StreamReader($archive.GetEntry('AppxManifest.xml').Open())
    try { [xml]$manifest = $reader.ReadToEnd() } finally { $reader.Dispose() }
} finally { $archive.Dispose() }
$identity = $manifest.Package.Identity
if (Get-AppxPackage -Name $identity.Name) { throw 'Run this test on a runner without an existing installation.' }

$kit = Join-Path ${env:ProgramFiles(x86)} 'Windows Kits\10\bin'
$signTool = Get-ChildItem "$kit\*\x64\signtool.exe" |
    Sort-Object { [version]$_.Directory.Parent.Name } -Descending | Select-Object -First 1
if (!$signTool) { throw 'Install the Windows SDK with SignTool.' }
$scratch = Join-Path $([IO.Path]::GetTempPath()) ('Chaathans-msix-' + [guid]::NewGuid())
# Hosted runners keep their temporary directory outside the package's virtualized AppData.
if ($env:RUNNER_TEMP) { $scratch = Join-Path $env:RUNNER_TEMP (Split-Path $scratch -Leaf) }
[void](New-Item -ItemType Directory -Path $scratch)
$certificate = $null
$installed = $null
try {
    $signed = Join-Path $scratch 'test.msix'
    Copy-Item -LiteralPath $packageFile -Destination $signed
    $parameters = @{
        Type = 'Custom'; Subject = $identity.Publisher; CertStoreLocation = 'Cert:\CurrentUser\My'
        KeyUsage = 'DigitalSignature'; KeyExportPolicy = 'NonExportable'; HashAlgorithm = 'SHA256'
        NotAfter = (Get-Date).AddHours(2)
        TextExtension = @('2.5.29.37={text}1.3.6.1.5.5.7.3.3', '2.5.29.19={text}')
    }
    $certificate = New-SelfSignedCertificate @parameters
    $public = Join-Path $scratch 'test.cer'
    Export-Certificate -Cert $certificate -FilePath $public | Out-Null
    Import-Certificate -FilePath $public -CertStoreLocation 'Cert:\LocalMachine\TrustedPeople' | Out-Null
    & $signTool.FullName sign /fd SHA256 /s My /sha1 $certificate.Thumbprint $signed
    if ($LASTEXITCODE -ne 0) { throw 'SignTool could not sign the temporary test copy.' }
    & $signTool.FullName verify /pa $signed
    if ($LASTEXITCODE -ne 0) { throw 'SignTool could not verify the temporary test signature.' }
    Add-AppxPackage -Path $signed
    $installed = Get-AppxPackage -Name $identity.Name
    if (!$installed -or $installed.Publisher -ne $identity.Publisher -or
        $installed.Version -ne [version]$identity.Version) { throw 'MSIX registration did not match the manifest.' }

    $application = $manifest.Package.Applications.Application
    $exe = Join-Path $installed.InstallLocation $application.Executable
    $result = Join-Path $scratch 'smoke-result.json'
    $command = @{
        PackageFamilyName = $installed.PackageFamilyName; AppId = $application.Id
        Command = (Get-Command node.exe -CommandType Application | Select-Object -First 1).Source
        Args = '"{0}" "{1}" --msix "{2}"' -f (Join-Path $PSScriptRoot 'smoke.cjs'), $exe, $result
        PreventBreakaway = $true
    }
    Invoke-CommandInDesktopPackage @command
    $deadline = (Get-Date).AddMinutes(5)
    while (!(Test-Path -LiteralPath $result) -and (Get-Date) -lt $deadline) { Start-Sleep -Seconds 1 }
    if (!(Test-Path -LiteralPath $result)) { throw 'The installed MSIX smoke test timed out.' }
    $outcome = Get-Content -Raw -LiteralPath $result | ConvertFrom-Json
    if (!$outcome.ok) { throw "Installed MSIX smoke failed: $($outcome.error)" }
    Write-Host "Verified MSIX registration, managed updates, UI and background watch for $($installed.PackageFamilyName)."
} finally {
    try {
        if ($installed) { Remove-AppxPackage -Package $installed.PackageFullName }
    } finally {
        if ($certificate) {
            $thumbprint = $certificate.Thumbprint
            Remove-Item -LiteralPath "Cert:\LocalMachine\TrustedPeople\$thumbprint" -ErrorAction SilentlyContinue
            Remove-Item -LiteralPath "Cert:\CurrentUser\My\$thumbprint" -DeleteKey -ErrorAction SilentlyContinue
        }
        Remove-Item -LiteralPath $scratch -Recurse -Force
    }
}
if ((Get-FileHash -LiteralPath $packageFile).Hash -ne $originalHash) { throw 'The unsigned output changed during signing.' }
