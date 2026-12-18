$ErrorActionPreference = 'Stop'
$srcDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$destDir = Join-Path $env:USERPROFILE '.gemini\config\plugins\agy-flow-pilot'

function Find-RealPython {
    $candidates = New-Object System.Collections.Generic.List[string]
    try {
        $pyLauncher = Get-Command py.exe -ErrorAction SilentlyContinue
        if ($pyLauncher) {
            $p = (& $pyLauncher.Source -3 -c "import sys; print(sys.executable)" 2>$null | Select-Object -First 1)
            if ($p) { $candidates.Add($p.Trim()) }
        }
    } catch {}
    foreach ($glob in @(
        "$env:APPDATA\uv\python\cpython-3*\python.exe",
        "$env:LOCALAPPDATA\uv\python\cpython-3*\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe",
        "$env:USERPROFILE\scoop\apps\python*\current\python.exe",
        "$env:USERPROFILE\miniconda3\python.exe",
        "$env:USERPROFILE\anaconda3\python.exe",
        "$env:ProgramFiles\Python3*\python.exe"
    )) {
        Get-Item $glob -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | ForEach-Object { $candidates.Add($_.FullName) }
    }
    Get-Command python.exe -All -ErrorAction SilentlyContinue | ForEach-Object {
        if ($_.Source -and $_.Source -notlike '*\WindowsApps\*') { $candidates.Add($_.Source) }
    }
    # Last-resort fallback: client embedded Python cache folders use hex hashes, so sort by LastWriteTime.
    Get-Item "$env:LOCALAPPDATA\Antigravity\python\*\python.exe" -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending |
        ForEach-Object { $candidates.Add($_.FullName) }
    foreach ($c in ($candidates | Select-Object -Unique)) {
        if (-not (Test-Path -LiteralPath $c)) { continue }
        if ((Get-Item -LiteralPath $c).Length -le 0) { continue }
        try {
            $ok = (& $c -S -B -c "import sys; print(int(sys.version_info >= (3, 10)))" 2>$null | Select-Object -First 1)
            if ($ok -and $ok.Trim() -eq '1') { return $c }
        } catch {}
    }
    throw "No usable Python 3.10+ interpreter found (WindowsApps shims skipped). Please install Python 3.10+ or uv Python."
}

function Stop-FlowPilotRuntime {
    param([string]$PluginDir)
    $normPlugin = [System.IO.Path]::GetFullPath($PluginDir).TrimEnd('\')
    $hostProcs = @(Get-CimInstance Win32_Process -Filter "Name = 'FlowPilotHost.exe'" -ErrorAction SilentlyContinue | Where-Object {
        ($_.ExecutablePath -and $_.ExecutablePath -like "$normPlugin*") -or
        ($_.CommandLine -and $_.CommandLine -like "*agy-flow-pilot*")
    })
    $serverPids = New-Object System.Collections.Generic.HashSet[int]
    foreach ($hp in $hostProcs) {
        if ($hp.ParentProcessId -gt 0) { [void]$serverPids.Add([int]$hp.ParentProcessId) }
    }
    $nodesDirs = New-Object System.Collections.Generic.List[string]
    $nodesDirs.Add((Join-Path $env:USERPROFILE '.gemini\antigravity\plugin_data\agy-flow-pilot\nodes'))
    if ($env:PLUGIN_DATA) {
        $nodesDirs.Add((Join-Path $env:PLUGIN_DATA 'nodes'))
    }
    foreach ($envDataDir in @(
        $env:ANTIGRAVITY_APP_DATA_DIR,
        $env:ANTIGRAVITY_SIDECAR_APP_DATA_DIR
    )) {
        if ($envDataDir) {
            $nodesDirs.Add((Join-Path $envDataDir 'plugin_data\agy-flow-pilot\nodes'))
        }
    }
    if ($env:ANTIGRAVITY_EXECUTABLE_DATA_DIR) {
        $curDir = $env:ANTIGRAVITY_EXECUTABLE_DATA_DIR
        for ($i = 0; $i -lt 8 -and $curDir; $i++) {
            $leaf = Split-Path -Leaf $curDir
            $parentDir = Split-Path -Parent $curDir
            if ($leaf -ieq 'sidecar_data' -and $parentDir) {
                if ((Test-Path -LiteralPath (Join-Path $parentDir 'brain') -PathType Container) -or
                    (Test-Path -LiteralPath (Join-Path $parentDir 'conversations') -PathType Container)) {
                    $nodesDirs.Add((Join-Path $parentDir 'plugin_data\agy-flow-pilot\nodes'))
                }
                break
            }
            if (-not $parentDir -or $parentDir -eq $curDir) { break }
            $curDir = $parentDir
        }
    }
    foreach ($nodesDir in ($nodesDirs | Select-Object -Unique)) {
        if ($nodesDir -and (Test-Path -LiteralPath $nodesDir)) {
            Get-ChildItem -LiteralPath $nodesDir -Filter '*.json' -ErrorAction SilentlyContinue | ForEach-Object {
                try {
                    $nodeObj = Get-Content -LiteralPath $_.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
                    if ($nodeObj -and $nodeObj.pid) { [void]$serverPids.Add([int]$nodeObj.pid) }
                } catch {}
            }
        }
    }
    $pyServers = @(Get-CimInstance Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe' OR Name LIKE 'python3%'" -ErrorAction SilentlyContinue | Where-Object {
        $cmd = [string]$_.CommandLine
        ($cmd -match 'agy-flow-pilot[/\\]sidecars[/\\]pilot[/\\]server\.py') -or
        ($cmd -match 'agy-flow-pilot[/\\]scripts[/\\]fast_io_mcp\.py') -or
        ($cmd -match '(?i)(?:^|\s|["''])fast_io_mcp\.py(?:\s|["'']|$)') -or
        ($cmd -match '(?i)(?:^|\s|["''])server\.py(?:\s|["'']|$)' -and $serverPids.Contains([int]$_.ProcessId))
    })
    $stoppedPids = New-Object System.Collections.Generic.List[int]
    foreach ($sp in $pyServers) {
        try {
            Stop-Process -Id ([int]$sp.ProcessId) -Force -ErrorAction SilentlyContinue
            $stoppedPids.Add([int]$sp.ProcessId)
        } catch {}
    }
    foreach ($hp in $hostProcs) {
        try {
            Stop-Process -Id ([int]$hp.ProcessId) -Force -ErrorAction SilentlyContinue
            $stoppedPids.Add([int]$hp.ProcessId)
        } catch {}
    }
    if ($stoppedPids.Count -gt 0) {
        foreach ($wpid in $stoppedPids) {
            try { Wait-Process -Id $wpid -Timeout 5 -ErrorAction SilentlyContinue } catch {}
        }
        Start-Sleep -Milliseconds 150
    }
}

function Copy-AllowlistedTree {
    param(
        [string]$SourceRoot,
        [string]$DestRoot,
        [string]$RelativeDir,
        [System.Collections.Generic.HashSet[string]]$ExpectedFiles = $null,
        [string[]]$SkipRelativeFiles = @()
    )
    $srcSub = Join-Path $SourceRoot $RelativeDir
    if (-not (Test-Path -LiteralPath $srcSub)) {
        throw "Missing required runtime directory: $RelativeDir"
    }
    $excludedDirNames = @('__pycache__', '.git', 'bin', 'obj', 'nodes')
    $excludedFilePatterns = @('*.pyc', '*.pyo', '*.pyd', '*.tmp', '*.bak', '*.log', '*.pdb', 'Thumbs.db', '.DS_Store')
    $skipSet = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
    foreach ($sf in $SkipRelativeFiles) {
        if ($sf) { [void]$skipSet.Add(($sf -replace '/', '\')) }
    }
    $stack = New-Object System.Collections.Generic.Stack[string]
    $stack.Push($RelativeDir)
    while ($stack.Count -gt 0) {
        $rel = $stack.Pop()
        $curSrc = Join-Path $SourceRoot $rel
        $curDst = Join-Path $DestRoot $rel
        New-Item -ItemType Directory -Path $curDst -Force | Out-Null
        foreach ($entry in (Get-ChildItem -LiteralPath $curSrc -Force)) {
            if ($entry.PSIsContainer) {
                $name = $entry.Name
                if (($excludedDirNames -contains $name) -or ($name -like '*.WebView2')) {
                    continue
                }
                $stack.Push((Join-Path $rel $name))
            } else {
                $skip = $false
                foreach ($pat in $excludedFilePatterns) {
                    if ($entry.Name -like $pat) {
                        $skip = $true
                        break
                    }
                }
                if (-not $skip) {
                    $relFilePath = (Join-Path $rel $entry.Name) -replace '/', '\'
                    if ($ExpectedFiles -ne $null) { [void]$ExpectedFiles.Add($relFilePath) }
                    if (-not $skipSet.Contains($relFilePath)) {
                        Copy-Item -LiteralPath $entry.FullName -Destination (Join-Path $curDst $entry.Name) -Force
                    }
                }
            }
        }
    }
}

$pyExe = Find-RealPython
$isSeparateInstall = [System.IO.Path]::GetFullPath($srcDir).TrimEnd('\') -ne [System.IO.Path]::GetFullPath($destDir).TrimEnd('\')
$expectedRelFiles = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
if ($isSeparateInstall) {
    Stop-FlowPilotRuntime -PluginDir $destDir
    if (Test-Path -LiteralPath $destDir) {
        Get-ChildItem -LiteralPath $destDir -Directory -Recurse -Filter '__pycache__' -Force -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    }
    New-Item -ItemType Directory -Path $destDir -Force | Out-Null

    # Copy all static runtime files first; mcp_config.json and sidecars\pilot\sidecar.json are written atomically below
    # with the real Python path already bound so a racing restart_policy=always never sees placeholder "python".
    $allowFiles = @(
        'VERSION',
        'plugin.json',
        'README.md',
        'LICENSE',
        'THIRD_PARTY_NOTICES.md',
        'scripts\fast_io_mcp.py'
    )
    foreach ($relFile in $allowFiles) {
        $srcFile = Join-Path $srcDir $relFile
        if (-not (Test-Path -LiteralPath $srcFile -PathType Leaf)) {
            throw "Missing required runtime file: $relFile"
        }
        [void]$expectedRelFiles.Add(($relFile -replace '/', '\'))
        $dstFile = Join-Path $destDir $relFile
        $dstParent = Split-Path -Parent $dstFile
        if ($dstParent -and (-not (Test-Path -LiteralPath $dstParent))) {
            New-Item -ItemType Directory -Path $dstParent -Force | Out-Null
        }
        Copy-Item -LiteralPath $srcFile -Destination $dstFile -Force
    }
    [void]$expectedRelFiles.Add('mcp_config.json')
    [void]$expectedRelFiles.Add('sidecars\pilot\sidecar.json')

    $allowDirs = @('assets', 'docs', 'rules', 'skills', 'sidecars')
    foreach ($relDir in $allowDirs) {
        Copy-AllowlistedTree -SourceRoot $srcDir -DestRoot $destDir -RelativeDir $relDir `
            -ExpectedFiles $expectedRelFiles -SkipRelativeFiles @('sidecars\pilot\sidecar.json')
    }
}

@'
import json, os, pathlib, sys
src = pathlib.Path(sys.argv[1])
dest = pathlib.Path(sys.argv[2])
py = os.path.realpath(sys.argv[3])


def write_json_atomic(target: pathlib.Path, obj: dict) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(str(tmp), str(target))


mcp_src = src / 'mcp_config.json'
mcp_dst = dest / 'mcp_config.json'
try:
    m = json.loads(mcp_src.read_text('utf-8-sig')) if mcp_src.is_file() else {}
except Exception:
    m = {}
if not isinstance(m, dict):
    m = {}
servers = m.get('mcpServers')
if not isinstance(servers, dict):
    servers = {}
servers['fast_io'] = {
    'command': py,
    'args': ['-S', '-B', '-u', '${PLUGIN_ROOT}/scripts/fast_io_mcp.py'],
    'tools': {
        'fast_io_grep': {'eager': True},
        'fast_io_glob_tree': {'eager': True},
        'fast_io_outline': {'eager': True},
    }
}
m['mcpServers'] = servers
write_json_atomic(mcp_dst, m)

sc_src = src / 'sidecars' / 'pilot' / 'sidecar.json'
sc_dst = dest / 'sidecars' / 'pilot' / 'sidecar.json'
sc = json.loads(sc_src.read_text('utf-8-sig'))
sc['command'] = py
write_json_atomic(sc_dst, sc)

# Post-write integrity assertion: never allow placeholder "python" to remain
for chk_p, chk_cmd in (
    (sc_dst, json.loads(sc_dst.read_text('utf-8')).get('command', '')),
    (mcp_dst, json.loads(mcp_dst.read_text('utf-8')).get('mcpServers', {}).get('fast_io', {}).get('command', '')),
):
    if not chk_cmd or os.path.basename(chk_cmd).lower() in ('python', 'python3') or not os.path.isfile(chk_cmd):
        raise SystemExit(f"Invalid bound Python in {chk_p}: {chk_cmd!r}")
'@ | & $pyExe -S -B - $srcDir $destDir $pyExe
if ($LASTEXITCODE -ne 0) { throw "Failed to write Flow Pilot config (exit $LASTEXITCODE)" }

if ($isSeparateInstall -and $expectedRelFiles.Count -gt 0) {
    # Prune stale files left behind by older plugin versions outside the allowlisted runtime manifest
    $destPrefix = [System.IO.Path]::GetFullPath($destDir).TrimEnd('\') + '\'
    Get-ChildItem -LiteralPath $destDir -File -Recurse -Force -ErrorAction SilentlyContinue | ForEach-Object {
        $full = [System.IO.Path]::GetFullPath($_.FullName)
        if ($full.StartsWith($destPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
            $rel = $full.Substring($destPrefix.Length)
            if (-not $expectedRelFiles.Contains($rel)) {
                Remove-Item -LiteralPath $full -Force -ErrorAction SilentlyContinue
            }
        }
    }
}

$installedVer = 'unknown'
try {
    $mObj = Get-Content -LiteralPath (Join-Path $destDir 'plugin.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($mObj -and $mObj.version) { $installedVer = [string]$mObj.version }
} catch {}

Write-Host "[Flow Pilot v$installedVer] Installed: $destDir" -ForegroundColor Green
Write-Host "[Flow Pilot v$installedVer] Bound Python: $pyExe" -ForegroundColor Cyan
