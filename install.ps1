param(
    [string]$StageOnly = '',
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$srcDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$destDir = Join-Path $env:USERPROFILE '.gemini\config\plugins\agy-flow-pilot'
$manifestFileName = '.install-manifest.json'

function Get-PythonPathVersionKey {
    param([string]$Path)
    if ($Path -match '(?i)cpython-(\d+)\.(\d+)(?:\.(\d+))?') {
        $patch = if ($Matches[3]) { [int]$Matches[3] } else { 0 }
        return @([int]$Matches[1], [int]$Matches[2], $patch)
    }
    if ($Path -match '(?i)(?:^|[\\/])python(\d+)\.(\d+)(?:\.(\d+))?(?:$|[\\/-])') {
        $patch = if ($Matches[3]) { [int]$Matches[3] } else { 0 }
        return @([int]$Matches[1], [int]$Matches[2], $patch)
    }
    if ($Path -match '(?i)(?:^|[\\/])python(\d)(\d+)(?:$|[\\/-])') {
        return @([int]$Matches[1], [int]$Matches[2], 0)
    }
    return @(0, 0, 0)
}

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
        Get-Item $glob -ErrorAction SilentlyContinue |
            Sort-Object -Property `
                @{ Expression = { (Get-PythonPathVersionKey $_.FullName)[0] }; Descending = $true }, `
                @{ Expression = { (Get-PythonPathVersionKey $_.FullName)[1] }; Descending = $true }, `
                @{ Expression = { (Get-PythonPathVersionKey $_.FullName)[2] }; Descending = $true }, `
                @{ Expression = { $_.FullName }; Descending = $true } |
            ForEach-Object { $candidates.Add($_.FullName) }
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
        [string[]]$SkipRelativeFiles = @(),
        [string[]]$IncludeFilePatterns = @()
    )
    $srcSub = Join-Path $SourceRoot $RelativeDir
    if (-not (Test-Path -LiteralPath $srcSub)) {
        throw "Missing required runtime directory: $RelativeDir"
    }
    $excludedDirNames = @('__pycache__', '.git', 'bin', 'obj', 'nodes', 'dist')
    $excludedFilePatterns = @('*.pyc', '*.pyo', '*.pyd', '*.tmp', '*.bak', '*.log', '*.pdb', '*.cs', '*.csproj', 'Thumbs.db', '.DS_Store')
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
                if (-not $skip -and $IncludeFilePatterns.Count -gt 0) {
                    $matchedInclude = $false
                    foreach ($inc in $IncludeFilePatterns) {
                        if ($entry.Name -like $inc) {
                            $matchedInclude = $true
                            break
                        }
                    }
                    if (-not $matchedInclude) { $skip = $true }
                }
                if (-not $skip) {
                    $relFilePath = (Join-Path $rel $entry.Name) -replace '/', '\'
                    if ($ExpectedFiles -ne $null) { [void]$ExpectedFiles.Add($relFilePath) }
                    if (-not $skipSet.Contains($relFilePath)) {
                        if (-not (Test-Path -LiteralPath $curDst -PathType Container)) {
                            New-Item -ItemType Directory -Path $curDst -Force | Out-Null
                        }
                        Copy-Item -LiteralPath $entry.FullName -Destination (Join-Path $curDst $entry.Name) -Force
                    }
                }
            }
        }
    }
}

function Copy-FlowPilotRuntime {
    param(
        [string]$SourceRoot,
        [string]$TargetRoot,
        [switch]$ForStaging,
        [System.Collections.Generic.HashSet[string]]$ExpectedFiles
    )
    $allowFiles = New-Object System.Collections.Generic.List[string]
    foreach ($f in @(
        'VERSION',
        'plugin.json',
        'README.md',
        'LICENSE',
        'THIRD_PARTY_NOTICES.md',
        'scripts\fast_io_mcp.py'
    )) {
        $allowFiles.Add($f)
    }
    if ($ForStaging) {
        $allowFiles.Add('install.ps1')
        $allowFiles.Add('mcp_config.json')
    }
    foreach ($relFile in $allowFiles) {
        $srcFile = Join-Path $SourceRoot $relFile
        if (-not (Test-Path -LiteralPath $srcFile -PathType Leaf)) {
            throw "Missing required runtime file: $relFile"
        }
        [void]$ExpectedFiles.Add(($relFile -replace '/', '\'))
        $dstFile = Join-Path $TargetRoot $relFile
        $dstParent = Split-Path -Parent $dstFile
        if ($dstParent -and (-not (Test-Path -LiteralPath $dstParent))) {
            New-Item -ItemType Directory -Path $dstParent -Force | Out-Null
        }
        Copy-Item -LiteralPath $srcFile -Destination $dstFile -Force
    }
    if (-not $ForStaging) {
        [void]$ExpectedFiles.Add('mcp_config.json')
        [void]$ExpectedFiles.Add('sidecars\pilot\sidecar.json')
    }

    Copy-AllowlistedTree -SourceRoot $SourceRoot -DestRoot $TargetRoot -RelativeDir 'assets' -ExpectedFiles $ExpectedFiles
    Copy-AllowlistedTree -SourceRoot $SourceRoot -DestRoot $TargetRoot -RelativeDir 'docs' -ExpectedFiles $ExpectedFiles -IncludeFilePatterns @('*.png')
    Copy-AllowlistedTree -SourceRoot $SourceRoot -DestRoot $TargetRoot -RelativeDir 'rules' -ExpectedFiles $ExpectedFiles
    Copy-AllowlistedTree -SourceRoot $SourceRoot -DestRoot $TargetRoot -RelativeDir 'skills' -ExpectedFiles $ExpectedFiles
    $sidecarSkip = if ($ForStaging) { @() } else { @('sidecars\pilot\sidecar.json') }
    Copy-AllowlistedTree -SourceRoot $SourceRoot -DestRoot $TargetRoot -RelativeDir 'sidecars' -ExpectedFiles $ExpectedFiles -SkipRelativeFiles $sidecarSkip
}

function Prune-StaleEntries {
    param(
        [string]$TargetRoot,
        [System.Collections.Generic.HashSet[string]]$ExpectedFiles
    )
    if ($ExpectedFiles.Count -le 0 -or (-not (Test-Path -LiteralPath $TargetRoot -PathType Container))) {
        return
    }
    $rootPrefix = [System.IO.Path]::GetFullPath($TargetRoot).TrimEnd('\') + '\'
    Get-ChildItem -LiteralPath $TargetRoot -File -Recurse -Force -ErrorAction SilentlyContinue | ForEach-Object {
        $full = [System.IO.Path]::GetFullPath($_.FullName)
        if ($full.StartsWith($rootPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
            $rel = $full.Substring($rootPrefix.Length)
            if (-not $ExpectedFiles.Contains($rel)) {
                Remove-Item -LiteralPath $full -Force -ErrorAction SilentlyContinue
            }
        }
    }
    Get-ChildItem -LiteralPath $TargetRoot -Directory -Recurse -Force -ErrorAction SilentlyContinue |
        Sort-Object { $_.FullName.Length } -Descending |
        ForEach-Object {
            if (@(Get-ChildItem -LiteralPath $_.FullName -Force -ErrorAction SilentlyContinue).Count -eq 0) {
                Remove-Item -LiteralPath $_.FullName -Force -ErrorAction SilentlyContinue
            }
        }
}

function Get-FileSha256Hex {
    param([string]$FilePath)
    return (Get-FileHash -LiteralPath $FilePath -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Test-IgnoredManifestRelPath {
    param([string]$RelPosix, [string]$ManifestName)
    if ($RelPosix -ieq $ManifestName) { return $true }
    if ($RelPosix -match '(?i)(^|/)(__pycache__|[^/]+\.WebView2)(/|$)') { return $true }
    $leaf = $RelPosix.Split('/')[-1]
    if ($leaf -like '*.pyc' -or $leaf -like '*.pyo' -or $leaf -ieq 'Thumbs.db' -or $leaf -ieq '.DS_Store') {
        return $true
    }
    return $false
}

function Assert-NoInstallDrift {
    param(
        [string]$TargetDir,
        [string]$ManifestName
    )
    $manifestPath = Join-Path $TargetDir $ManifestName
    if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
        return
    }
    $manifestObj = $null
    try {
        $manifestObj = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
    } catch {
        throw "Invalid $ManifestName in $TargetDir; inspect local edits or re-run with -Force to overwrite."
    }
    if (-not $manifestObj -or (-not $manifestObj.files)) {
        throw "Malformed $ManifestName in $TargetDir; inspect local edits or re-run with -Force to overwrite."
    }

    $drifts = New-Object System.Collections.Generic.List[string]
    $tracked = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
    foreach ($prop in $manifestObj.files.PSObject.Properties) {
        $relPosix = ($prop.Name -replace '\\', '/').TrimStart('/')
        [void]$tracked.Add($relPosix)
        $expectedHash = [string]$prop.Value
        $fullPath = Join-Path $TargetDir ($relPosix -replace '/', '\')
        if (-not (Test-Path -LiteralPath $fullPath -PathType Leaf)) {
            $drifts.Add("MISSING   $relPosix")
        } else {
            $actualHash = Get-FileSha256Hex -FilePath $fullPath
            if ($actualHash -ine $expectedHash) {
                $drifts.Add("MODIFIED  $relPosix")
            }
        }
    }

    $rootPrefix = [System.IO.Path]::GetFullPath($TargetDir).TrimEnd('\') + '\'
    Get-ChildItem -LiteralPath $TargetDir -File -Recurse -Force -ErrorAction SilentlyContinue | ForEach-Object {
        $full = [System.IO.Path]::GetFullPath($_.FullName)
        if ($full.StartsWith($rootPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
            $relPosix = $full.Substring($rootPrefix.Length) -replace '\\', '/'
            if (-not (Test-IgnoredManifestRelPath -RelPosix $relPosix -ManifestName $ManifestName)) {
                if (-not $tracked.Contains($relPosix)) {
                    $drifts.Add("UNTRACKED $relPosix")
                }
            }
        }
    }

    if ($drifts.Count -gt 0) {
        Write-Host "[Flow Pilot] Refusing to overwrite locally modified install directory: $TargetDir" -ForegroundColor Red
        foreach ($d in $drifts) {
            Write-Host "  - $d" -ForegroundColor Yellow
        }
        throw "Detected $($drifts.Count) local file change(s) vs $ManifestName. Edit the source repository instead, or pass -Force to overwrite."
    }
}

function Write-InstallManifest {
    param(
        [string]$TargetDir,
        [string]$ManifestName,
        [string]$Version
    )
    $rootPrefix = [System.IO.Path]::GetFullPath($TargetDir).TrimEnd('\') + '\'
    $entries = New-Object System.Collections.Generic.List[object]
    Get-ChildItem -LiteralPath $TargetDir -File -Recurse -Force -ErrorAction SilentlyContinue | ForEach-Object {
        $full = [System.IO.Path]::GetFullPath($_.FullName)
        if ($full.StartsWith($rootPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
            $relPosix = $full.Substring($rootPrefix.Length) -replace '\\', '/'
            if (-not (Test-IgnoredManifestRelPath -RelPosix $relPosix -ManifestName $ManifestName)) {
                $entries.Add([pscustomobject]@{
                    Rel = $relPosix
                    Full = $full
                })
            }
        }
    }
    $sorted = @($entries | Sort-Object -Property Rel)
    $filesMap = [ordered]@{}
    foreach ($item in $sorted) {
        $filesMap[$item.Rel] = Get-FileSha256Hex -FilePath $item.Full
    }
    $manifestObj = [ordered]@{
        schemaVersion  = 1
        plugin         = 'agy-flow-pilot'
        version        = $Version
        installedAtUtc = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
        files          = $filesMap
    }
    $jsonText = ($manifestObj | ConvertTo-Json -Depth 4) + "`n"
    $manifestPath = Join-Path $TargetDir $ManifestName
    $tmpPath = Join-Path $TargetDir (".$ManifestName.$PID.tmp")
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($tmpPath, $jsonText, $utf8NoBom)
    Move-Item -LiteralPath $tmpPath -Destination $manifestPath -Force
}

function Test-PathIsSameOrAncestor {
    param(
        [string]$CandidatePath,
        [string]$ProtectedPath
    )
    if ([string]::IsNullOrWhiteSpace($CandidatePath) -or [string]::IsNullOrWhiteSpace($ProtectedPath)) {
        return $false
    }
    $cand = [System.IO.Path]::GetFullPath($CandidatePath).TrimEnd('\')
    $prot = [System.IO.Path]::GetFullPath($ProtectedPath).TrimEnd('\')
    if ($cand -ieq $prot) { return $true }
    if ($prot.StartsWith($cand + '\', [System.StringComparison]::OrdinalIgnoreCase)) { return $true }
    return $false
}

function Test-PathIsSameOrDescendant {
    param(
        [string]$CandidatePath,
        [string]$RootPath
    )
    if ([string]::IsNullOrWhiteSpace($CandidatePath) -or [string]::IsNullOrWhiteSpace($RootPath)) {
        return $false
    }
    $cand = [System.IO.Path]::GetFullPath($CandidatePath).TrimEnd('\')
    $root = [System.IO.Path]::GetFullPath($RootPath).TrimEnd('\')
    if ($cand -ieq $root) { return $true }
    if ($cand.StartsWith($root + '\', [System.StringComparison]::OrdinalIgnoreCase)) { return $true }
    return $false
}

$expectedRelFiles = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)

if (-not [string]::IsNullOrWhiteSpace($StageOnly)) {
    $stageDir = [System.IO.Path]::GetFullPath($StageOnly)
    $pluginsRoot = Split-Path -Parent $destDir
    foreach ($protected in @($srcDir, $destDir, $pluginsRoot, $env:USERPROFILE)) {
        if (Test-PathIsSameOrAncestor -CandidatePath $stageDir -ProtectedPath $protected) {
            throw "StageOnly directory must not be or enclose protected path '$protected': $stageDir"
        }
    }
    if (Test-PathIsSameOrDescendant -CandidatePath $stageDir -RootPath $destDir) {
        throw "StageOnly directory must not be inside install directory '$destDir': $stageDir"
    }
    if (Test-Path -LiteralPath $stageDir) {
        if (-not (Test-Path -LiteralPath $stageDir -PathType Container)) {
            throw "StageOnly target exists and is not a directory: $stageDir"
        }
        $existingEntries = @(Get-ChildItem -LiteralPath $stageDir -Force -ErrorAction Stop)
        if ($existingEntries.Count -gt 0) {
            throw "StageOnly target directory must not exist or must be empty ($($existingEntries.Count) existing item(s)): $stageDir"
        }
    } else {
        New-Item -ItemType Directory -Path $stageDir -Force | Out-Null
    }
    Copy-FlowPilotRuntime -SourceRoot $srcDir -TargetRoot $stageDir -ForStaging -ExpectedFiles $expectedRelFiles

    $stagedMcp = Get-Content -LiteralPath (Join-Path $stageDir 'mcp_config.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    $stagedSidecar = Get-Content -LiteralPath (Join-Path $stageDir 'sidecars\pilot\sidecar.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    if ([string]$stagedMcp.mcpServers.fast_io.command -ne 'python') {
        throw "Staged mcp_config.json command must remain placeholder 'python', got '$($stagedMcp.mcpServers.fast_io.command)'"
    }
    if ([string]$stagedSidecar.command -ne 'python') {
        throw "Staged sidecars\pilot\sidecar.json command must remain placeholder 'python', got '$($stagedSidecar.command)'"
    }
    Write-Host "[Flow Pilot] Staged clean package tree ($($expectedRelFiles.Count) files): $stageDir" -ForegroundColor Green
    exit 0
}

if (-not $Force) {
    Assert-NoInstallDrift -TargetDir $destDir -ManifestName $manifestFileName
}

$pyExe = Find-RealPython
$isSeparateInstall = [System.IO.Path]::GetFullPath($srcDir).TrimEnd('\') -ne [System.IO.Path]::GetFullPath($destDir).TrimEnd('\')
if ($isSeparateInstall) {
    Stop-FlowPilotRuntime -PluginDir $destDir
    if (Test-Path -LiteralPath $destDir) {
        Get-ChildItem -LiteralPath $destDir -Directory -Recurse -Filter '__pycache__' -Force -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    }
    New-Item -ItemType Directory -Path $destDir -Force | Out-Null

    # Copy all static runtime files first; mcp_config.json and sidecars\pilot\sidecar.json are written atomically below
    # with the real Python path already bound so a racing restart_policy=always never sees placeholder "python".
    Copy-FlowPilotRuntime -SourceRoot $srcDir -TargetRoot $destDir -ExpectedFiles $expectedRelFiles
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
    # Protect .install-manifest.json from pruning before writing the updated snapshot
    [void]$expectedRelFiles.Add($manifestFileName)
    Prune-StaleEntries -TargetRoot $destDir -ExpectedFiles $expectedRelFiles
}

$installedVer = 'unknown'
try {
    $mObj = Get-Content -LiteralPath (Join-Path $destDir 'plugin.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($mObj -and $mObj.version) { $installedVer = [string]$mObj.version }
} catch {}

Write-InstallManifest -TargetDir $destDir -ManifestName $manifestFileName -Version $installedVer

Write-Host "[Flow Pilot v$installedVer] Installed: $destDir" -ForegroundColor Green
Write-Host "[Flow Pilot v$installedVer] Bound Python: $pyExe" -ForegroundColor Cyan
