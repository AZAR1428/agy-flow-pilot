# Flow Pilot · Fast I/O 与执行规范

- **Fast I/O**：多词搜用 `fast_io_grep`，字面量设 `is_regex=false`；大文件先 `fast_io_outline`，可配 `page` 翻页或 `symbol` 看代码段；列目录找文件用 `fast_io_glob_tree`。
- **真实 Python**：Windows 避开 WindowsApps 空 `python`/`python3`，改用真实 3.10+ 路径。
- **进度播报**：多步任务先一句说明目标，连续 5 步或遇关键进展与卡点时附一句进度，不长程沉默。
