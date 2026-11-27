param([switch]$OfflineWebView)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
if (!(Get-Command uv -ErrorAction SilentlyContinue)) { throw 'uv is missing from PATH.' }
if (!(Get-Command cargo -ErrorAction SilentlyContinue)) { throw 'Rust MSVC toolchain is missing from PATH.' }

Push-Location $root
try {
    uv sync --locked --managed-python --group build
    if ($LASTEXITCODE) { throw 'Syncing the Python build environment failed.' }
    uv run --no-sync python -c "import sys, sysconfig; sys.exit(sysconfig.get_platform() != 'win-amd64')"
    if ($LASTEXITCODE) { throw 'Build with Python 3.11 x64.' }
    uv run --no-sync python -m PyInstaller --noconfirm --workpath build/pyinstaller --distpath build/artifacts config/packaging/runner.spec
    if ($LASTEXITCODE) { throw 'Building the Python runner failed.' }
    foreach ($asset in @(
        'build/artifacts/rpa-runner/rpa-runner.exe',
        'build/artifacts/rpa-runner/_internal/playwright/driver/node.exe',
        'build/artifacts/rpa-runner/_internal/playwright/driver/package/cli.js'
    )) {
        if (!(Test-Path -LiteralPath $asset -PathType Leaf)) { throw "Missing runner asset: $asset" }
    }

    npm.cmd ci --no-audit --no-fund
    if ($LASTEXITCODE) { throw 'Installing desktop dependencies failed.' }
    $buildArgs = @('run', 'tauri', 'build', '--', '--target', 'x86_64-pc-windows-msvc',
        '--config', 'src/main/tauri.release.conf.json')
    if ($OfflineWebView) {
        $buildArgs += @('--config', 'src/main/tauri.offline.conf.json')
    }
    & npm.cmd @buildArgs
    if ($LASTEXITCODE) { throw 'Building the Tauri installer failed.' }

    $metadata = cargo metadata --manifest-path src/main/Cargo.toml --format-version 1 --no-deps --locked | ConvertFrom-Json
    if ($LASTEXITCODE) { throw 'Reading the Cargo output directory failed.' }
    $config = Get-Content -LiteralPath src/main/tauri.conf.json -Raw -Encoding UTF8 | ConvertFrom-Json
    $bundle = Join-Path $metadata.target_directory 'x86_64-pc-windows-msvc/release/bundle/nsis'
    $name = '{0}_{1}_x64-setup.exe' -f $config.productName, $config.version
    $installers = New-Item -ItemType Directory -Path build/installer -Force
    $installer = Join-Path $installers.FullName $name
    Copy-Item -LiteralPath (Join-Path $bundle $name) -Destination $installer -Force
    Get-FileHash -LiteralPath $installer -Algorithm SHA256
} finally {
    Pop-Location
}
