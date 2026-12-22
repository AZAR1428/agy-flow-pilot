# Flow Pilot · Fast I/O 与执行规范

- **Fast I/O**：≤800行小文件并行 `read_file`；已挂 MCP 时多词搜 `fast_io_grep`（字面量 `is_regex=false`）、大文件 `fast_io_outline`（`page`/`symbol`）、目录树 `fast_io_glob_tree`；无 MCP 节点读 `fast-io` 技能走 `--cli`。
- **真实 Python**：Windows 避开 WindowsApps 空 `python`/`python3`，改用真实 3.10+ 路径。
- **进度播报**：主会话优先 `update_focus`，仅阶段切换或卡点附一句简报；子代理与 `/swarm` 节点静默直出结果。
