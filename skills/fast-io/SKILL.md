---
name: fast-io
description: Subagent and /swarm worker CLI reference for Flow Pilot Fast I/O (`grep`, `outline`, `glob_tree`) with <=8.8KB zero-spill output when plugin MCP tools are not mounted (子代理/蜂群无MCP时的多词代码检索、大文件符号大纲与目录树命令行). Do not load when `fast_io_*` MCP tools are already mounted or for single small-file reads.
---

# Fast I/O Local CLI (`--cli`)

`/swarm` workers and subagents without inherited or enabled plugin MCP tools do not have `fast_io_*` mounted. When you need multi-query code search, large-file symbol outlines (with pagination or symbol body drilldown), or `.gitignore`-aware directory trees without triggering ~10 KB tool-output disk spill, invoke the plugin script directly in `--cli` mode using a real Python 3.10+ interpreter.

- Script path: `$env:USERPROFILE\.gemini\config\plugins\agy-flow-pilot\scripts\fast_io_mcp.py`
- Output cap: always `<= 8.8 KB` UTF-8, read-only, never blocked by config flags.

## 1. Locate a real Python 3.10+ interpreter (Windows PowerShell 5.1)

Skip zero-byte WindowsApps `python.exe`/`python3.exe` shims and sort versioned directories numerically descending (so `Python312` ranks ahead of `Python39`):

```powershell
$pyVer = {
    param([string]$p)
    if ($p -match '(?i)cpython-(\d+)\.(\d+)(?:\.(\d+))?') { return @([int]$Matches[1], [int]$Matches[2], $(if ($Matches[3]) { [int]$Matches[3] } else { 0 })) }
    if ($p -match '(?i)(?:^|[\\/])python(\d)(\d+)(?:$|[\\/-])') { return @([int]$Matches[1], [int]$Matches[2], 0) }
    return @(0, 0, 0)
}
$cands = New-Object System.Collections.Generic.List[string]
Get-Command py.exe -EA SilentlyContinue | ForEach-Object { $p = (& $_.Source -3 -c "import sys; print(sys.executable)" 2>$null | Select-Object -First 1); if ($p) { $cands.Add($p.Trim()) } }
foreach ($g in @(
    "$env:APPDATA\uv\python\cpython-3*\python.exe",
    "$env:LOCALAPPDATA\uv\python\cpython-3*\python.exe",
    "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe",
    "$env:USERPROFILE\scoop\apps\python*\current\python.exe",
    "$env:USERPROFILE\miniconda3\python.exe",
    "$env:USERPROFILE\anaconda3\python.exe",
    "$env:ProgramFiles\Python3*\python.exe"
)) {
    Get-Item $g -EA SilentlyContinue | Sort-Object `
        @{ Expression = { (& $pyVer $_.FullName)[0] }; Descending = $true }, `
        @{ Expression = { (& $pyVer $_.FullName)[1] }; Descending = $true }, `
        @{ Expression = { (& $pyVer $_.FullName)[2] }; Descending = $true }, `
        @{ Expression = { $_.FullName }; Descending = $true } | ForEach-Object { $cands.Add($_.FullName) }
}
Get-Command python.exe -All -EA SilentlyContinue | Where-Object { $_.Source -notlike '*\WindowsApps\*' } | ForEach-Object { $cands.Add($_.Source) }
Get-Item "$env:LOCALAPPDATA\Antigravity\python\*\python.exe" -EA SilentlyContinue | Sort-Object LastWriteTime -Descending | ForEach-Object { $cands.Add($_.FullName) }
$py = $cands | Select-Object -Unique | Where-Object { (Test-Path -LiteralPath $_) -and (Get-Item -LiteralPath $_).Length -gt 0 -and ((& $_ -S -B -c "import sys; print(int(sys.version_info >= (3, 10)))" 2>$null | Select-Object -First 1) -eq '1') } | Select-Object -First 1
$fio = Join-Path $env:USERPROFILE '.gemini\config\plugins\agy-flow-pilot\scripts\fast_io_mcp.py'
```

## 2. Commands & examples

### `grep` — multi-query search (auto-uses `rg`, safe timeout fallback)

```powershell
# Literal search containing regex metacharacters ()[]{}
& $py -S -B $fio --cli grep --literal 'foo(bar)' C:\path\to\repo

# Multi-query search (up to 15 queries) with glob filter and count mode
& $py -S -B $fio --cli grep -q 'FlowPilotEngine' -q 'force_stop_tree' --glob '*.py' --mode count C:\path\to\repo

# Case-insensitive regex with 2 lines of context
& $py -S -B $fio --cli grep -i -C 2 'def\s+handle_\w+' C:\path\to\repo
```

Useful flags: `--literal` (`-F` / `--no-regex`), `-i` (`--ignore-case`), `-q` (repeatable query), `--glob` (`*.py` or `src/**/*.ts`), `--exclude-dir`, `--mode` (`matches` | `files_only` | `count`), `-C` (`0..5`), `--max-matches`.

### `outline` — file skeleton, pagination & symbol body drilldown

Supports `.py`, `.ts`/`.tsx`/`.js`/`.jsx`, `.cs`, `.go`, `.rs`, `.md`, `.html` (`<script>` prioritized first), `.css`, `.json`, `.yaml`, `.vue` (up to 30 files per call).

```powershell
# Page 1 and page 2 of a large file
& $py -S -B $fio --cli outline C:\path\to\engine.py
& $py -S -B $fio --cli outline C:\path\to\engine.py --page 2

# Jump straight to a symbol's line range and bounded code body
& $py -S -B $fio --cli outline C:\path\to\engine.py --symbol FlowPilotEngine
& $py -S -B $fio --cli outline C:\path\to\ui.html -s handleHostIncomingMessage
```

### `glob_tree` — `.gitignore`-aware tree or glob file search

```powershell
& $py -S -B $fio --cli glob_tree C:\path\to\repo --max-depth 4
& $py -S -B $fio --cli glob_tree C:\path\to\repo '*.cs' --max-depth 6
```

### JSON stdin mode (for complex paths or patterns)

```powershell
'{"queries":["alpha","beta"],"paths":["C:/path/to/repo"],"is_regex":false}' | & $py -S -B $fio --cli grep -
```
