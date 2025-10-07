# Registers this folder as a Houdini package in every houdiniXX.X prefs dir.
# Houdini then loads the tool straight from this folder - edits here are live, nothing to copy.
#   install.ps1            -> install
#   install.ps1 -Uninstall -> remove
param([switch]$Uninstall)

$ErrorActionPreference = "Stop"
$toolDir = ($PSScriptRoot -replace '\\', '/')
$docs    = [Environment]::GetFolderPath('MyDocuments')
$prefs   = @(Get-ChildItem -Path $docs -Directory -Filter 'houdini*' -ErrorAction SilentlyContinue)
if ($env:HOUDINI_USER_PREF_DIR) { $prefs += Get-Item $env:HOUDINI_USER_PREF_DIR.Replace('__HVER__', '*') -ErrorAction SilentlyContinue }

if (-not $prefs) { Write-Warning "No houdini* preference folders found in $docs. Start Houdini once, then rerun."; exit 1 }

$json = @"
{
    "hpath": "$toolDir"
}
"@

foreach ($p in $prefs | Sort-Object FullName -Unique) {
    $pkgFile = Join-Path $p.FullName 'packages\quick_wedge.json'
    if ($Uninstall) {
        if (Test-Path $pkgFile) { Remove-Item $pkgFile; Write-Host "Removed  $pkgFile" }
    } else {
        New-Item -ItemType Directory -Force -Path (Split-Path $pkgFile) | Out-Null
        Set-Content -Path $pkgFile -Value $json -Encoding ASCII
        Write-Host "Installed $pkgFile -> $toolDir"
    }
}
Write-Host "Restart Houdini to apply."
