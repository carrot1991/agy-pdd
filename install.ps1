#Requires -Version 5.1
<#
.SYNOPSIS
  One-command installer / updater / uninstaller for agy-pdd on Windows.

.EXAMPLE
  irm https://raw.githubusercontent.com/carrot1991/agy-pdd/main/install.ps1 | iex

.EXAMPLE
  .\install.ps1 -Ref v2.2.3
  .\install.ps1 -Uninstall
  .\install.ps1 update --check
  .\install.ps1 update --prompt
  .\install.ps1 config --auto-update notify

.NOTES
  Because [CmdletBinding()] enables PowerShell common parameters (-InformationAction /
  -InformationVariable), use `.\install.ps1 update --prompt` instead of `-i`.
#>

[CmdletBinding()]
param(
  [Parameter(Position = 0)]
  [string]$Command = "",
  [string]$Ref = "main",
  [switch]$Uninstall,
  [switch]$SkipValidate,
  [Parameter(ValueFromRemainingArguments = $true)]
  [string[]]$RestArgs = @()
)

$ErrorActionPreference = "Stop"

$RepoSlug = "carrot1991/agy-pdd"
$PluginName = "agy-pdd"
$PluginsDir = Join-Path $HOME ".gemini\config\plugins"
$TargetDir = Join-Path $PluginsDir $PluginName

if ($Uninstall) {
  if (Test-Path -LiteralPath $TargetDir) {
    Remove-Item -LiteralPath $TargetDir -Recurse -Force
    Write-Host "Uninstalled $PluginName from $TargetDir."
  } else {
    Write-Host "$PluginName is not installed at $TargetDir."
  }
  exit 0
}

$PythonCmd = $null
foreach ($candidate in @("python", "python3", "py")) {
  $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
  if ($cmd) {
    $PythonCmd = $cmd.Source
    break
  }
}
if (-not $PythonCmd) {
  throw "Python 3.10+ is required to install and run agy-pdd. Please install Python from https://www.python.org/downloads/."
}

if ($Command -in @("update", "config")) {
  $ScriptDirFwd = if ($PSScriptRoot) { $PSScriptRoot } else { "" }
  $InstallPy = $null
  if ($ScriptDirFwd -and (Test-Path -LiteralPath (Join-Path $ScriptDirFwd "scripts\install.py"))) {
    $InstallPy = Join-Path $ScriptDirFwd "scripts\install.py"
  } elseif (Test-Path -LiteralPath (Join-Path $TargetDir "scripts\install.py")) {
    $InstallPy = Join-Path $TargetDir "scripts\install.py"
  }
  if (-not $InstallPy) {
    throw "scripts\install.py not found (run from checkout or install agy-pdd first)."
  }
  & $PythonCmd $InstallPy $Command @RestArgs
  exit $LASTEXITCODE
}

$ExtraArgs = @()
if ($SkipValidate) {
  $ExtraArgs += "--skip-validate"
}

$ScriptDir = if ($PSScriptRoot) { $PSScriptRoot } else { "" }
if ($ScriptDir -and (Test-Path -LiteralPath (Join-Path $ScriptDir "plugin.json")) -and (Test-Path -LiteralPath (Join-Path $ScriptDir "scripts\install.py"))) {
  & $PythonCmd (Join-Path $ScriptDir "scripts\install.py") "install" "--copy" @ExtraArgs
  exit $LASTEXITCODE
}

$TempDir = Join-Path ([System.IO.Path]::GetTempPath()) ("agy-pdd-install-" + [System.Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $TempDir -Force | Out-Null

try {
  if ($Ref -match '^v[0-9]') {
    $ArchiveUrl = "https://github.com/$RepoSlug/archive/refs/tags/$Ref.zip"
  } else {
    $ArchiveUrl = "https://github.com/$RepoSlug/archive/refs/heads/$Ref.zip"
  }

  $ZipPath = Join-Path $TempDir "source.zip"
  Write-Host "Downloading $PluginName ($Ref) from $ArchiveUrl ..."
  Invoke-WebRequest -Uri $ArchiveUrl -OutFile $ZipPath -UseBasicParsing

  $ExtractDir = Join-Path $TempDir "extracted"
  Expand-Archive -Path $ZipPath -DestinationPath $ExtractDir -Force

  $PluginJson = Get-ChildItem -Path $ExtractDir -Recurse -Filter "plugin.json" -Depth 2 | Select-Object -First 1
  if (-not $PluginJson) {
    throw "Downloaded archive does not contain plugin.json."
  }

  $SourceRoot = $PluginJson.Directory.FullName
  & $PythonCmd (Join-Path $SourceRoot "scripts\install.py") "install" "--copy" @ExtraArgs
  if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
  }
} finally {
  if (Test-Path -LiteralPath $TempDir) {
    Remove-Item -LiteralPath $TempDir -Recurse -Force -ErrorAction SilentlyContinue
  }
}
