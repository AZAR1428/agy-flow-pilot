# Flow Pilot 工程不变量、升级核对与发版手册

> 本文档仅保留在源码仓 `docs/`，被 `install.ps1` 与 `scripts/release_package.py` 严格排除在运行目录和 `.zip` 安装包之外，对日常对话消耗 **0 常驻 Token**。

---

## 1. 编号不变量（I1–I10）

| 编号 | 约束名称 | 不可违背规则 | 对应验证 / 回归 |
| --- | --- | --- | --- |
| **I1** | `sidecar_data` 目录反推 | `sidecars/pilot/engine.py`（`_resolve_app_data_dir`）与 `install.ps1`（`Stop-FlowPilotRuntime`）必须优先按 `ANTIGRAVITY_SIDECAR_APP_DATA_DIR` / `ANTIGRAVITY_APP_DATA_DIR` / `ANTIGRAVITY_EXECUTABLE_DATA_DIR` 向上回溯定位 `sidecar_data` 父目录（确认存在 `brain` 或 `conversations` 子目录），仅全部缺失时才回退 `~/.gemini/antigravity`。 | `resolve_app_data_dir` |
| **I2** | 非桌面端 / CLI 来源跳过桌面删盘 | `engine.py` 的 `_is_conversation_removed` 在显式 `deleted`/`archived`/`killed` 及 `annotations` 标志判定之后、桌面 `conversations/<cid>.db` 存在性校验之前，若 `summary.source` 精确匹配 `CORTEX_TRAJECTORY_SOURCE_CLI` / `CLI`（或以 `_SOURCE_CLI` 结尾，避免把 `CORTEX_TRAJECTORY_SOURCE_CASCADE_CLIENT` 误判为 CLI）或 `appDataDir`/`app_data_dir` 非空且不等于当前桌面端目录名（大小写不敏感），必须直接返回 `False`，不硬编码 `antigravity-cli` 路径。 | `cli_source_summary_not_purged_without_desktop_db` |
| **I3** | Jetbox 增量合并与 FS 轮询收敛 | Jetbox 在线及短时断连重连期（`< 30s`）内，回退 `GetAllCascadeTrajectories` 仅返回内存态会话时必须与 `_jetbox_summaries` 合并而不是整表覆盖，保护置顶项与磁盘缓存；NTFS 下过滤 `-wal`/`-shm`/`.tmp` 瞬态抖动，仅在真实增删超 3 秒无推送或存在未流订阅活跃会话时执行单次补偿同步。 | `jetbox_partial_getall_merge_and_delete`、`jetbox_fs_convergence_and_ntfs_wal_filter` |
| **I4** | Swarm `ls_start_ts` 跨重启守卫 | `members.json` 中未终止的 `IDLE` 成员仅在 `lastModifiedTime` 晚于当前 LS 启动时间（`_ls_start_ts`）时视作同轮待命 worker，避免重启后把旧成员重新拉活；活跃运行态子代理保持流式真实模型，不被 `members.json` 覆写。 | `swarm_roster_ls_start_ts_guard`、`swarm_roster_model_switch_sync` |
| **I5** | `WAITING_FOR_USER` 状态与动画独立 | 主会话并行执行步骤不得压制 `WAITING` 审批态识别；子代理 `waitingSteps` 必须冒泡汇总至主卡片与顶栏 `waitingApprovalCount`；审批等待在顶栏、圆点、卡片、36×36 最小图标与贴边细条中保持独立琥珀色静态视觉，不与 `running` / `alert` 的脉冲动画混用；大帧裁剪保留 `mainTrajectoryUpdate.waitingSteps` 与 `executionStatus`。 | `parallel_and_subagent_waiting_approval`、`enums_canary_and_distill_waiting_steps` |
| **I6** | `fast_io` 零依赖、防落盘与只读注解 | `scripts/fast_io_mcp.py` 必须零第三方依赖并可在 `python -S -B -u` 下启动；3 个工具全部声明 `readOnlyHint: true` 与 `destructiveHint: false`（默认 `Auto`/`Turbo` 下免弹窗自动放行）；单次输出硬限 `<= 8,800` UTF-8 字节以避开客户端约 10 KB 落盘机制；`install.ps1` 与 `skills/fast-io/SKILL.md` 的 Python 探测按 `(Major, Minor)` 数字语义降序并跳过零字节 WindowsApps 占位。 | `fast_io_mcp_uri_and_rg`、`install_python_priority_and_sort_order` |
| **I7** | `VERSION` 单一真源与宿主哈希同步 | 根目录 `VERSION` 为唯一版本号真源，升版时必须同步更新 `plugin.json`、`sidecars/pilot/server.py`、`sidecars/pilot/backend/__init__.py`、`scripts/fast_io_mcp.py`、`sidecars/pilot/ui.html`、`sidecars/pilot/host/AssemblyInfo.cs`、`sidecars/pilot/host/HudWindow.cs`、`sidecars/pilot/host/Program.cs`、`README.md` 与 `tests/replay_fixture.py`；随后执行 `scripts/build_host.ps1` 通过 `--self-test`，把 `VERSION+src.<hash12>` 写入 PE `ProductVersion` 并保持 `IMAGE_DEBUG_DIRECTORY == (0, 0)`。 | `version_single_source`、`pre_publish_audit.py`、`build_host.ps1` |
| **I8** | 发布前隐私与审计红线 | 推送和打包前必须零告警通过 `scripts/pre_publish_audit.py --tracked-only`。禁止在产品名后 24 字符内拼写客户端版本号（触发 `RE_CLIENT_VERSION_PIN`，文档统一写“客户端 2.43.0”“CLI 1.6.2”）；禁止出现带具体数字的内部模型占位键（触发 `RE_MODEL_PLACEHOLDER`，统一写 `MODEL_PLACEHOLDER_*`）；禁止提交密钥、高熵凭据、个人用户路径、非 `users.noreply.github.com` 邮箱与内网 IP。 | `pre_publish_audit.py` |
| **I9** | 源码仓唯一编辑源与 `.install-manifest.json` | 一切代码修改只在源码仓完成，禁止直接改 `%USERPROFILE%\.gemini\config\plugins\agy-flow-pilot`；`install.ps1` 部署后写入 `.install-manifest.json` 记录受管文件 SHA-256，下次安装前自动比对，发现运行目录被手改则打印差异并中止（传 `-Force` 才覆盖）；运行目录与安装包均排除 `*.cs`、`*.csproj`、`docs/*.md`、`tests/` 及开发脚本。 | `install.ps1` 实测 |
| **I10** | 小版本同步确定性安装包 | 每次小版本发版都经 `scripts/release_package.py` 调用 `install.ps1 -StageOnly` 复用同一白名单，用 Python `zipfile` 生成确定性 `.zip`（正斜杠、路径排序、固定时间戳 `2026-01-01 00:00:00`、根层直出 `plugin.json` 与 `install.ps1`）与 `SHA256SUMS.txt`；包内 `mcp_config.json` 与 `sidecar.json` 保持占位 `"command": "python"`，且必须通过严格包内 Schema 校验（本机已装 CLI 时叠加 `agy plugin validate --strict --json <zip>` `findings == []`）与远端资产回查。 | `release_package.py` |

---

## 2. 客户端 / CLI 升级核对表

每次客户端（如客户端 2.43.0）或 CLI（如 CLI 1.6.2）升级后，按顺序核查以下 6 项：

1. **目录与环境变量**：检查侧车进程环境变量 `ANTIGRAVITY_EXECUTABLE_DATA_DIR` / `ANTIGRAVITY_SIDECAR_APP_DATA_DIR` / `PLUGIN_DATA` 及 CLI 独立目录行为是否变化（对应 I1、I2）。
2. **协议枚举与 SchemaCanary**：打开面板观察是否出现 `SchemaCanary` 降级提示；核查新增 `CASCADE_RUN_STATUS_*`、`CORTEX_STEP_STATUS_*`、`waitingSteps`、`executionStatus`、`executorMetadatasUpdate` 与 `TOKEN_TYPE_*` 分组。
3. **模型命名与配额**：检查新模型 slug（含无版本号模型名及新代号如 `gemini-helium-high`）动态格式化效果、`maxContextTokens` 流式校准与 `quotaInfo.remainingFraction` 读取。
4. **插件 Schema 与权限模式**：对源码仓和发布 `.zip` 运行 `agy plugin validate --strict --json`，确认 `findings == []`；复核 `fast_io` 的 `readOnlyHint` / `destructiveHint` 在默认权限模式下的免弹窗行为。
5. **桌面浮窗与多屏 DPI**：若宿主代码或版本有变动，运行 `.\scripts\build_host.ps1` 验证 `--self-test`、`IMAGE_DEBUG_DIRECTORY == (0, 0)`、负向 `--url` 拦截（exit 2）以及双屏异 DPI 贴边/恢复位置。
6. **本地工具探测**：检查 Python 3.10+ 语义版本降序探测与 `rg.exe`（含编辑器内置 / WinGet / Scoop）探测路径是否仍有效。

---

## 3. 历史踩坑与回归索引

- **后台长时脚本误报超时**：已将连续静默阈值放宽至 30 分钟（`BG_SCRIPT_STALL_SILENCE_SEC = 1800.0`），见 `bg_script_30min_continuous_silence_threshold`。
- **CLI 会话无桌面 `.db` 被误判删除**：CLI 1.6.2 将会话存放在独立目录，通过 I2 规则放行，见 `cli_source_summary_not_purged_without_desktop_db`。
- **`Python39` 字典序排在 `Python312` 之前**：`install.ps1` 与 `skills/fast-io/SKILL.md` 已改为 `(Major, Minor, Patch)` 数字元组降序，并过滤零字节 WindowsApps 占位。
- **跨文件版本或宿主二进制过期**：发版前必须同步 `VERSION` 与其余版本号文件并重跑 `scripts/build_host.ps1`，由 `pre_publish_audit.py` 自动阻断。
- **注释头静态版本号漂移**：非版本真源模块的顶部注释不再写具体版本号，避免每次小版本产生无意义修改。

---

## 4. 小版本校验、部署与发版命令（Windows PowerShell 5.1）

> 下面示例使用 `$py` 指向本机真实 Python 3.10+（例如 `%LOCALAPPDATA%\Programs\Python\Python312\python.exe`），避免调用 WindowsApps 空 `python` 占位。

### 本地回归与宿主编译

```powershell
& $py -S -B .\tests\replay_fixture.py
Get-ChildItem .\sidecars\pilot\web\*.js | ForEach-Object { node --check $_.FullName }
.\scripts\build_host.ps1
& $py -S -B .\scripts\pre_publish_audit.py --tracked-only
```

### 本地部署到运行目录

```powershell
# 常规部署（检测到运行目录被手改会自动拦截）
.\install.ps1

# 确认以源码仓覆盖恢复一致
.\install.ps1 -Force
```

### 干跑构建确定性安装包（不打标签、不推送）

```powershell
# 未提交改动阶段可用 --allow-dirty 做本地验证
& $py -S -B .\scripts\release_package.py --allow-dirty

# 洁净工作区验证（要求 main 分支且无未提交改动）
& $py -S -B .\scripts\release_package.py
```

### 正式发版（提交完成且工作区洁净后执行）

```powershell
& $py -S -B .\scripts\release_package.py --publish
```

脚本会串行执行远端标签同步、工作区与分支检查、三方版本校验、测试与语法/隐私审计、`-StageOnly` 白名单暂存、确定性 `.zip` 打包、包内容硬断言、`agy plugin validate --strict --json <zip>`、`SHA256SUMS.txt` 生成、注解标签 `v<ver>` 推送、`gh release create --verify-tag` 以及远端资产数量与 SHA-256 回查。
