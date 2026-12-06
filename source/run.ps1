param(
    [Parameter(Mandatory)]
    [ValidateSet('Install', 'Verify')]
    [string] $Action
)

$ErrorActionPreference = 'Stop'
$project = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$workRelative = 'work/vofa-monitor'
$work = [IO.Path]::GetFullPath((Join-Path $project $workRelative))
$projectPrefix = $project.TrimEnd([IO.Path]::DirectorySeparatorChar) + [IO.Path]::DirectorySeparatorChar
if (-not $work.StartsWith($projectPrefix, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Run output must stay under the project root.'
}
$wheels = Join-Path $work 'wheels'
$dependencies = Join-Path $work 'deps'
$temp = Join-Path $work 'tmp'
$wheel = Join-Path $wheels 'pyserial-3.5-py2.py3-none-any.whl'
$log = Join-Path $work ("{0}-{1}.log" -f $Action.ToLowerInvariant(), (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
New-Item -ItemType Directory -Path $wheels,$temp -Force | Out-Null

$previous = @{}
foreach ($name in @('TEMP', 'TMP', 'PYTHONPATH')) {
    $previous[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}
$env:TEMP = $env:TMP = $temp
$env:PYTHONPATH = @($PSScriptRoot, $dependencies, $wheel) -join [IO.Path]::PathSeparator

Push-Location -LiteralPath $project
try {
    $before = @(git status --porcelain --untracked-files=all -- . ':(exclude)work')
    if ($Action -eq 'Install') {
        $arguments = @('-3.12', '-B', '-m', 'pip', '--disable-pip-version-check', '--no-cache-dir', 'download', '--only-binary=:all:', '--no-deps', '--dest', $wheels, 'pyserial==3.5', 'Pillow==12.3.0', 'stcgal==1.10', 'tqdm==4.70.1', 'colorama==0.4.6')
    } else {
        $arguments = @('-3.12', '-B', (Join-Path $PSScriptRoot 'verify.py'), $work)
    }
    Write-Output "Working directory: $project"
    Write-Output "Run: py $($arguments -join ' ')"
    Write-Output "Log: $log"
    & py @arguments *> $log
    $result = $LASTEXITCODE
    if ($Action -eq 'Install' -and $result -eq 0) {
        $pillow = @(Get-ChildItem -LiteralPath $wheels -Filter 'pillow-12.3.0-cp312-cp312-win_amd64.whl' -File)
        if ($pillow.Count -ne 1) { throw 'Expected one Pillow wheel for 64-bit CPython 3.12 on Windows' }
        $extract = @('-3.12', '-B', '-m', 'zipfile', '-e', $pillow[0].FullName, $dependencies)
        Write-Output "Run: py $($extract -join ' ')"
        & py @extract *>> $log
        $result = $LASTEXITCODE
    }
    Get-Content -LiteralPath $log
    Write-Output "Exit status: $result"
    $after = @(git status --porcelain --untracked-files=all -- . ':(exclude)work')
    $unexpected = $after | Where-Object { $_ -notin $before }
    if ($unexpected) {
        Write-Warning "New Git status entries outside work/: $($unexpected -join ', ')"
    }
} finally {
    Pop-Location
    foreach ($name in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($name, $previous[$name], 'Process')
    }
}
exit $result
