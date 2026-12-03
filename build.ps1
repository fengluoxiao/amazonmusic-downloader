param([switch]$SkipDependencies)
$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    if (-not $SkipDependencies) {
        & py -3.12 (Join-Path $PSScriptRoot 'tools\bundle_dependencies.py')
        if ($LASTEXITCODE -ne 0) { throw 'Dependency bundle build failed.' }
    }
    $payload = Join-Path $PSScriptRoot 'build\dependencies.zip'
    if (-not (Test-Path -LiteralPath $payload)) { throw 'Missing build\dependencies.zip. Run without -SkipDependencies first.' }
    $compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    $appSource = Join-Path $PSScriptRoot 'amazon_music_winui.py'
    $launcherSource = Join-Path $PSScriptRoot 'launcher\ExeLauncher.cs'
    $output = Join-Path $PSScriptRoot 'dist\AmazonMusic360RA.exe'
    New-Item -ItemType Directory -Path (Join-Path $PSScriptRoot 'dist') -Force | Out-Null
    & $compiler /nologo /target:winexe /platform:x64 /optimize+ `
        /reference:System.Windows.Forms.dll /reference:System.Drawing.dll `
        /reference:System.IO.Compression.dll /reference:System.IO.Compression.FileSystem.dll `
        "/resource:$appSource,amazon_music_winui.py" "/resource:$payload,dependencies.zip" `
        "/out:$output" $launcherSource
    if ($LASTEXITCODE -ne 0) { throw 'EXE compilation failed.' }
    Get-Item -LiteralPath $output | Select-Object Name, Length
    Get-FileHash -LiteralPath $output -Algorithm SHA256
}
finally { Pop-Location }
