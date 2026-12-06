# Flow Pilot · 读写路由、进度播报与 PS 5.1 规范

## 1. 读写路由与并行批处理
- **常规读取**：单文件或已知行段（`<=800` 行/`45 KiB`）并行调原生 `read_file`；互不依赖的检索、读写与编辑均同回合并行发起。
- **探索与大文件**（有 `fast_io_*` 时优先）：多词搜用 `fast_io_grep`（默认正则，字面量括号设 `is_regex=false`），`>800` 行先 `fast_io_outline` 取骨架，目录树/模糊找用 `fast_io_glob_tree`。
- **无 MCP 降级**：改用并行 `read_file`，或用真实 Python 调 `$env:USERPROFILE\.gemini\config\plugins\agy-flow-pilot\scripts\fast_io_mcp.py --cli <grep|outline|glob_tree>`。

## 2. Windows PowerShell 5.1 护栏
- **禁写 `&&`/`||`**：`run_command` 跑 PS 5.1，依赖步骤用 `;` 配 `$LASTEXITCODE`/`$?`，独立校验用 `;` 合并一次跑。
- **禁裸调缺失/占位命令**：不裸调 `grep`/`rg`/`fd`/`head`/`tail`/`wc`/`jq`/`which`/`realpath` 及 WindowsApps 空 `python`/`python3`；跑 Python 用本机真实 3.10+ 绝对路径（如 `$env:APPDATA\uv\python\...\python.exe`）。

## 3. 执行进度播报
- **边做边说**：动手前一句话说明目标；有关键发现、切方向、卡点或连续 4～5 步时同回合附一句进度，严禁全程沉默。
- **进度条同步**：3 步及以上任务同步调 `update_steps`/`update_focus`。
