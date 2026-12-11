[CmdletBinding()]
param(
    [string]$Python = "",
    [ValidateSet("api", "qq", "web", "live2d", "speech", "vision", "automation", "memory", "study")]
    [string[]]$Features = @(),
    [switch]$SkipFrontend,
    [switch]$NoZip,
    [switch]$Console,
    # Leave the official plugin packages out of the portable build (core only).
    # The catalog still ships, so the admin page can download matching official
    # packages on demand or install a local personai-plugin-*.zip.
    [switch]$NoOfficialPlugins
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot

if (-not $Python) {
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        throw "uv is required. See docs/python-environment.md."
    }
    $SyncArgs = @("sync", "--locked", "--group", "build", "--inexact", "--project", $Root)
    foreach ($Feature in $Features) { $SyncArgs += @("--extra", $Feature) }
    & uv @SyncArgs
    if ($LASTEXITCODE -ne 0) { throw "uv sync failed with exit code $LASTEXITCODE" }
    $Python = Join-Path (Join-Path (Join-Path $Root ".venv") "Scripts") "python.exe"
}

if (-not $SkipFrontend) {
    Push-Location (Join-Path $Root "ui")
    try {
        & npm run build
        if ($LASTEXITCODE -ne 0) {
            throw "Frontend build failed with exit code $LASTEXITCODE"
        }
    } finally {
        Pop-Location
    }
}

& $Python -c "import PyInstaller"
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller is missing. Run uv sync --locked --group build first."
}

$env:PERSONAI_BUILD_CONSOLE = if ($Console) { "1" } else { "0" }
$env:PERSONAI_BUILD_FEATURES = ($Features -join ",")

# Official plugin packages (decision 0014): one zip per plugin this build can
# run, and the catalog filtered to them, which the build ships.
$PackageDir = Join-Path (Join-Path $Root "build") "official-plugins"
if (Test-Path -LiteralPath $PackageDir) {
    Remove-Item -LiteralPath $PackageDir -Recurse -Force
}
$BuildFeatures = @("api") + $Features
& $Python (Join-Path $PSScriptRoot "official_plugins.py") --package $PackageDir --features ($BuildFeatures -join ",")
if ($LASTEXITCODE -ne 0) {
    throw "Official plugin packaging failed with exit code $LASTEXITCODE"
}
$env:PERSONAI_OFFICIAL_CATALOG = Join-Path $PackageDir "official-plugins.json"
Write-Host "Portable features: $(if ($Features.Count) { $Features -join ', ' } else { 'core only' })"
Push-Location $Root
try {
    $Spec = Join-Path (Join-Path $Root "packaging") "personai.spec"
    & $Python -m PyInstaller --noconfirm --clean $Spec
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller failed with exit code $LASTEXITCODE"
    }
} finally {
    Pop-Location
}

$PortableDir = Join-Path (Join-Path $Root "dist") "PersonAI"
if (-not (Test-Path -LiteralPath (Join-Path $PortableDir "PersonAI.exe"))) {
    throw "Portable executable was not produced: $PortableDir"
}

# Runtime for sandboxed plugins (decision 0008): the pinned official archive from
# build/vendor/python-runtime/, checked by SHA-256 and file list. Never downloaded.
& $Python (Join-Path $PSScriptRoot "bundle_runtime.py") $PortableDir
if ($LASTEXITCODE -ne 0) {
    throw "Plugin runtime bundling failed with exit code $LASTEXITCODE"
}

# Official plugin packages ship inside the build (decision 0014), where the
# admin page installs them from; a few hundred KB of plain .py files.
if (-not $NoOfficialPlugins) {
    $BundledPackages = Join-Path (Join-Path $PortableDir "packages") "official"
    New-Item -ItemType Directory -Path $BundledPackages -Force | Out-Null
    Get-ChildItem -LiteralPath $PackageDir -Filter "personai-plugin-*.zip" | ForEach-Object {
        Copy-Item -LiteralPath $_.FullName -Destination $BundledPackages -Force
    }
}

Set-Content -LiteralPath (Join-Path $PortableDir "portable.flag") -Value "" -Encoding Ascii
Copy-Item -LiteralPath (Join-Path $Root "README.md") -Destination $PortableDir -Force

if (-not $NoZip) {
    $ReleaseDir = Join-Path $Root "release"
    New-Item -ItemType Directory -Path $ReleaseDir -Force | Out-Null
    $Version = "0.3.0"
    $PyprojectPath = Join-Path $Root "pyproject.toml"
    if (Test-Path -LiteralPath $PyprojectPath) {
        $PyprojectText = Get-Content -LiteralPath $PyprojectPath -Raw -Encoding UTF8
        $VersionMatch = [regex]::Match($PyprojectText, '(?m)^\s*version\s*=\s*["'']([^"'']+)["'']')
        if ($VersionMatch.Success) {
            $Version = $VersionMatch.Groups[1].Value.Trim()
        }
    }
    $Archive = Join-Path $ReleaseDir "PersonAI-$Version-windows-portable.zip"
    if (Test-Path -LiteralPath $Archive) {
        Remove-Item -LiteralPath $Archive -Force
    }
    Compress-Archive -Path (Join-Path $PortableDir "*") -DestinationPath $Archive
    Write-Host "Portable archive: $Archive"
    Get-ChildItem -LiteralPath $PackageDir -Filter "personai-plugin-*.zip" | ForEach-Object {
        Copy-Item -LiteralPath $_.FullName -Destination $ReleaseDir -Force
        Write-Host "Official plugin package: $(Join-Path $ReleaseDir $_.Name)"
    }
}

Write-Host "Portable directory: $PortableDir"
