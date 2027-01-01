# Flow Pilot (`agy-flow-pilot`)

给 **Google Antigravity** 用的轻量化状态监控与本地文件检索插件（Windows / Python 3.10+ / MIT）。

![Flow Pilot 实时胶囊与上下文拆解视图](docs/hud-preview.png)

---

## 为什么写这个插件

日常用 Google Antigravity 开多个任务或跑 `/swarm` 时，有两个常见麻烦：

1. **后台运行状态不透明**：切去写别的代码时，很难一眼判断后台是在正常输出、长时思考、等待审批，还是已经卡顿、上下文撑满或缓存失效。
2. **批量检索容易触发落盘**：常规 MCP 返回稍微超过 10 KB，客户端就会写成临时文件，Agent 还得再多花一两轮 `read_file` 去读盘，又慢又占上下文。

Flow Pilot 只聚焦这两件事，并且保持克制——**纯本机 `127.0.0.1` 只读监控**，不改全局配置，也不在后台擅自替你发「继续」。

---

## 主要功能

### 1. 实时状态栏、最小纯图标与贴边隐藏桌面窗
- **默认开启桌面浮窗（可随时收起）**：新装默认弹出原生 Windows WebView2 胶囊窗，支持一键收起回主窗口 Plugins 或右侧面板并立即回收独立宿主与 WebView2 进程树（无 WebView2 环境自动退回内嵌面板）。
- **核心运行态一眼看清**：基于 JSON Patch 增量 SSE 实时推送每个主会话、子代理与 Swarm 节点的 `tok/s` 生成速度、首字与长时静默思考耗时、思考占比与过度思考提示、并行与子代理等待审批状态（琥珀色高亮并冒泡汇总至顶栏）、配额耗尽与低配额提醒（余量 `≤ 20%` 时显示克制小徽章）、缓存命中率和超时提醒；有活跃或待审批子代理时常驻展开，其余不活跃子代理折叠为单行。
- **`36×36` 最小纯图标与贴边隐藏**：全部空闲时桌面窗自动缩成 `36×36` 蓝色波形图标（新任务、审批等待或告警自动弹回），运行中点击左上角图标也可手动收起；拖到左 / 右屏幕外边缘松手自动吸附并缩成 `6×36px` 状态色细条（支持运行、审批等待、告警、离线配色），多屏内接缝不误触，悬停滑出、拖离解除。
- **上下文结构拆解**：复用本地流帧数据，不发额外请求即可拆分系统、规则、工具返回、对话历史各自占比，并将通用工具项转为可读中文标签；连续缓存未命中时卡片提前亮标提示。
- **把控制权留给人**：纯只读监控加显式手动控流，卡片提供一键聚焦宿主机对话、唤醒、中断步骤与强制停止整棵级联任务树（`ForceStopCascadeTree`）操作。
- **多屏混合 DPI 拓扑记忆**：原生宿主按显示器拓扑键分别记住各屏配置下的物理坐标，支持跨屏混合缩放比拖放、防误按 `Alt+F4` 关闭与休眠唤醒后归位。

### 2. Fast I/O 只读三件套（`≤ 8.8 KB` 零落盘）
- 常规读小文件（`≤ 800` 行或 `45 KiB`）继续走原生并行 `read_file`；全仓探索、多词检索和大文件看骨架由三个常驻 Eager 只读工具接手，输出统一控制在 `8.8 KB` 以内直出，不触发客户端写临时文件：
  - `fast_io_grep`：单次最多并发搜 15 个词；自动检测本机 `rg`（ripgrep）加速执行，未安装或遇到高级正则特性时自动切入隔离 Python 子进程并在墙钟超时后立即中止，避免回溯卡死主 MCP 服务；支持 `include_glob` 与嵌套 `.gitignore`，按文件保底首条再按剩余预算公平展开。
  - `fast_io_glob_tree`：感知嵌套 `.gitignore` 的目录树与 glob 文件检索（完整保留 `.exe`/`.png`/`.pdf` 等项目资产）。
  - `fast_io_outline`：一次提取最多 30 个文件的顶层符号与 `[Lstart-Lend]` 行号，支持 Python、TS/JS、C#、Go、Rust、Markdown、HTML（优先列出 `<script>` JS 符号，再补结构与 `<style>` 摘要）、CSS、JSON、YAML、Vue；新增 `page` 翻页访问超大文件后半段，以及 `symbol` 下钻直读目标符号代码段。
- 纯 Python 标准库实现、零第三方依赖；`--cli` 模式无条件放行，配套 `skills/fast-io/SKILL.md` 供未挂载插件 MCP 的子代理与 `/swarm` Worker 直接调用；内置路径护栏，拒绝直接扫描裸盘符（如 `C:\`）或整个用户家目录。

### 3. 极简规则集与子代理技能
- `rules/AGENTS.md`（约 `0.5 KB`）：去除与客户端原生工具说明重复的条款，仅保留三条高收益规则——Fast I/O 路由与翻页/下钻提示、Windows 避开 WindowsApps 空 `python` 占位、多步任务简短进度播报。
- `skills/fast-io/SKILL.md`：向子代理与 `/swarm` Worker 提供 `--cli grep/outline/glob_tree` 的真实 Python 探测与参数示例。
- 零 Hook 设计，每轮对话无额外脚本冷启动开销。

![Fast I/O 零溢盘引擎与轻量化架构](docs/fast-io-overview.png)

---

## 快速安装

环境要求：Windows 10/11、Python 3.10+、Google Antigravity（可选安装 `rg` / ripgrep 以获得更快检索速度）。

### 方式一：从 GitHub Release 安装包安装（推荐）

从 [Releases](https://github.com/AZAR1428/agy-flow-pilot/releases) 下载对应版本的 `agy-flow-pilot-v4.1.4.zip` 与 `SHA256SUMS.txt`（可选用 `Get-FileHash` 核对 SHA-256），解压至任意本地目录后在 PowerShell 中运行：

```powershell
cd agy-flow-pilot-v4.1.4
.\install.ps1
```

### 方式二：从源码仓安装（开发 / 贡献）

```powershell
git clone https://github.com/AZAR1428/agy-flow-pilot.git
cd agy-flow-pilot
.\install.ps1
```

> **提示（Workspace Trust）**：在客户端中打开源码仓目录时，若弹出 **Workspace Trust** 受限模式提示（受限模式下会禁用本地脚本运行与部分任务），请先将源码仓目录加入信任区，或直接在系统 PowerShell 窗口中执行 `.\install.ps1` 与构建测试命令。

安装脚本会执行以下操作：
- 按白名单把运行时必需文件、`README.md` 与 `docs\*.png` 展示图拷贝到 `%USERPROFILE%\.gemini\config\plugins\agy-flow-pilot\`（C# 源码 `*.cs`/`*.csproj`、`docs\*.md` 工程文档、开发脚本与测试代码不会带入运行目录）。
- 热更新前自动校验目标目录的 `.install-manifest.json`：若检测到已安装目录中的文件曾被直接手改，脚本会列出差异文件并中止覆盖，避免静默覆盖手工修改；确认要以源码仓覆盖时传入 `.\install.ps1 -Force` 即可。
- 停止旧版运行进程，清理遗留 `__pycache__` 与历史残留文件，按语义版本号降序优先探测并绑定本机独立 Python 3.10+（或 `uv` / `scoop` / `conda` Python，仅全机缺失时才按修改时间回退客户端本地缓存；缓存目录随客户端更新清理后重跑 `install.ps1` 即可）并写入运行配置（`mcp_config.json` 保持 `${PLUGIN_ROOT}/scripts/fast_io_mcp.py` 相对插件根路径）。
- **绝不修改 `~/.gemini/config/config.json` 或 `~/.gemini/config/hooks.json`**。

### 可选：在 `Request Review` 模式下放行只读 Fast I/O

`fast_io` 三个工具均已声明 `readOnlyHint: true` 与 `destructiveHint: false`。在默认 `Auto` / `Turbo` 权限模式下，这三个只读工具会自动免弹窗放行，无需额外配置；仅当你把客户端权限模式切换为 `Request Review` 且希望免弹窗调用时，再在客户端 **Settings → Agent → Permissions**（或输入框底部权限模式切换器）中添加以下放行规则，无需手改本地配置文件：

```text
mcp(agy-flow-pilot_fast_io/*)
```

---

## 目录结构

```text
agy-flow-pilot/
├── VERSION                    # 唯一版本号真源 (4.1.4)
├── plugin.json                # 插件清单与元信息 (v4.1.4)
├── mcp_config.json            # fast_io 3 工具 Eager MCP 配置
├── install.ps1                # 白名单安装、-StageOnly 暂存导出与漂移防覆盖脚本
├── LICENSE                    # MIT 开源许可
├── THIRD_PARTY_NOTICES.md     # 微软 WebView2 SDK 许可声明
├── assets/
│   └── logo.svg               # 插件图标
├── docs/                      # README 展示图（*.png 随安装部署；UPGRADE_INVARIANTS.md 仅留源码仓）
├── rules/
│   └── AGENTS.md              # Fast I/O 路由、真实 Python 与进度播报规则 (~0.5 KB)
├── skills/
│   └── fast-io/
│       └── SKILL.md           # 子代理与 /swarm Worker 的 --cli 速查技能
├── scripts/
│   ├── fast_io_mcp.py         # 零依赖 <=8.8 KB Fast I/O MCP 与 --cli 引擎
│   ├── build_host.ps1         # 宿主编译脚本（先跑自测再出无符号生产二进制）
│   ├── pre_publish_audit.py   # 发布前隐私、密钥、版本同步与 PE 二进制自检脚本
│   └── release_package.py     # 确定性 .zip 安装包构建、校验与 GitHub Release 发版脚本
├── tests/
│   ├── replay_fixture.py      # 确定性流帧回放与 JSON Patch 单元测试套件
│   └── fixtures/              # 脱敏合成回放夹具
└── sidecars/
    └── pilot/
        ├── sidecar.json       # 辅助面板与侧边栏入口配置（启用 hide_floating_composer）
        ├── engine.py          # 本地流订阅、连接复用、遥测汇总与控流调度
        ├── server.py          # 本地安全网关、SSE /api/events 与 /api/cmd 通道
        ├── ui.html            # 前端壳页（主窗口面板与桌面独立窗双模式）
        ├── backend/           # 模块化后端（协议解析、JSON Patch、Schema 监测等）
        ├── web/               # 模块化前端 ES 模块与样式表
        └── host/              # 原生 WebView2 宿主多文件 C# 工程 (.csproj) 与运行组件
```

---

## 近期版本变化

- **v4.1.4**：全量模型目录同步、档位路由与高思考枚举徽标、多工具串行诊断与校准键合并——
  - **补拉 `GetAvailableModels` 全量模型表**：`_sync_models_if_needed` 在 `GetCascadeModelConfigData` 基础上增量读取 `GetAvailableModels`（带异常隔离回退），补齐 `*-tiered-*` 及后台执行模型的显示名称、上下文上限、`thinkingLevel` 与 `tieredModelIds` 档位归属，消除首轮未解析占位符。
  - **档位路由、`TL=100` 与工具串行克制提示**：抽屉模型栏仅在命中档位别名（`Tier: pro` / `Tier: flash`）或非标准高思考档（`TL>=100`，附带低思考轮次提醒）时展示琥珀色徽标；基于同步工具步骤真实 `startedAt -> completedAt` 区间检测单轮多工具零重叠串行状态并展示静音提示（客户端恢复并行执行后自动隐去）。
  - **历史测速校准键去版本号合并**：对 `model_calibration.json` 读写路径中的 `GEMINI 4 <元素代号>` 与去版本号后的 `GEMINI <元素代号>` 自动合并归一，保持跨版本测速与吞吐预估连续性。
- **v4.1.3**：客户端 2.43.0 与 CLI 1.6.2 适配、安装防误改保护与确定性发布包流水线——
  - **修复 CLI 来源会话误判删除**：`engine.py` 的 `_is_conversation_removed` 对 `source` 为 `CORTEX_TRAJECTORY_SOURCE_CLI`（精确匹配或 `_SOURCE_CLI` 结尾，不影响 `CORTEX_TRAJECTORY_SOURCE_CASCADE_CLIENT` 桌面会话）或外部 `appDataDir` 的会话跳过桌面目录 `.db` 存在性校验，仅按显式删除/归档标志清理，消除 CLI 1.6.2 独立数据目录引发的误删，并补齐回归测试与去版本号 Gemini / Helium 模型标签解析测试（`23/23`）。
  - **安装白名单收口与防覆盖保护**：`install.ps1` 排除 `*.cs`/`*.csproj` 与 `docs\*.md` 不进运行目录，新增 `.install-manifest.json` 覆盖前 SHA-256 校验（检测到运行目录被手改默认中止，传 `-Force` 覆盖）、`-StageOnly <Dir>` 纯净打包导出模式及语义版本号降序 Python 探测（修复 `Python39` 排在 `Python312` 前的问题），同步更新 `skills/fast-io/SKILL.md`。
  - **确定性 Release 安装包与工程文档固化**：新增纯标准库 `scripts/release_package.py`（复用 `install.ps1 -StageOnly`、确定性 Python `zipfile` 打包、`agy plugin validate --strict --json` 严格校验与 `SHA256SUMS.txt` 生成）和 0 常驻 Token 的 `docs/UPGRADE_INVARIANTS.md`，清理 11 处旧版注释头并更新权限说明与 Release 安装指引。
- **v4.1.2**：后台长时脚本超时防误报优化——将主会话、子代理与无流 SQLite 回退的后台脚本超时门槛统一放宽至 30 分钟连续静默（`BG_SCRIPT_STALL_SILENCE_SEC = 1800.0`），中途有新日志输出自动重置计时，消除静默下载大文件、长时编译或缓冲脚本的“后台超时”误报。
- **v4.1.1**：客户端新契约适配、Jetbox 轮询收敛与全新安装体验统一——
  - **新装默认开启桌面浮窗与 Jetbox 轮询收敛**：统一后端 `DEFAULT_HUD_CONFIG["enabled"] = True` 及宿主管理回退值，消除新装前后端默认值分裂；Jetbox 稳态在线时收敛文件系统监听触发的全量 `GetAllCascadeTrajectories` 轮询，并在 Windows NTFS 下过滤 `-wal`/`-shm`/`.tmp` 瞬态文件抖动，仅在存在未流订阅活跃会话或真实会话文件增删超 3 秒无推送时执行单次补偿同步。
  - **协议枚举对齐与 Swarm 切模型同步**：补齐 `CANCELING`、`BUSY`、`INTERRUPTED`、`INVALID` 及 `listingPermissionDenied` 状态校验，大包裁剪保留 `mainTrajectoryUpdate.waitingSteps`；读取 Swarm `members.json` 的 `applied_model`/`model`/`desired_model` 并在非运行态按标准化模型键即时刷新子代理行模型显示。
  - **Python 探测顺序修复与规范化声明**：`install.ps1` 与 `skills/fast-io/SKILL.md` 将本机独立 Python 与 `uv` 全部前置，客户端本地缓存目录降为最后备选并改为按 `LastWriteTime` 倒序选取；`plugin.json` 补齐官方 `$schema`，`SKILL.md` 补充反向触发说明，更新权限设置路径为 `Settings → Agent → Permissions`。
- **v4.1.0**：运行目录解析、双重审批与协议对齐修复，精简死管道并新增轻量低配额提示——
  - **运行目录与审批修复**：新增 `_resolve_app_data_dir()` 从 `ANTIGRAVITY_EXECUTABLE_DATA_DIR` 向上回溯定位真实应用数据目录并在启动日志打印路径；解除主会话并行工具与审批态互斥限制，补齐子代理 / Swarm Worker `waitingSteps` 审批冒泡与护栏，不再漏报并行或子代理待批；扩充 `install.ps1` 与 `skills/fast-io/SKILL.md` 的 Python 探测链（支持 `uv` 与客户端内置 Python）。
  - **协议对齐与低配额提醒**：修正 `members.json` 下划线字段读取与未终止待命成员显示（保留活跃运行态不被覆写），识别 `RESOURCE_EXHAUSTED` / 429 配额耗尽；修复 5 元组子代理用量解包错位与无显式索引后台任务回退；兼容 `TOKEN_TYPE_*` 分组与新版文件工具名，持久化流式实测模型上下文上限，未就绪占位改为 `--`，阻止未解析模型占位键写入校准表；零额外 RPC 复用模型配置中的 `quotaInfo.remainingFraction`，仅在剩余 `≤ 20%` 时显示克制低配额角标；辅助面板启用 `hide_floating_composer`。
  - **Fast I/O 与精简瘦身**：`fast_io_mcp.py` 扩展探测编辑器内置 / WinGet / Scoop `rg.exe`、补齐空闲自动刷盘与双斜杠 `file://` URI 解码；净删全链路废弃 `fastIoConfig`、`install.ps1` 遗留全局 `hooks.json` 迁移逻辑、`annotations/` 目录轮询、猜测别名、失效 `conversation-change` 监听与 `HudWindow.cs` 约 30 个闲置命令别名，同步安装 `README.md` 与 `docs/` 展示图。
- **v4.0.0**：全栈模块化重构与遥测/检索双升级——
  - **后端、协议与可测试性**：将 `sidecars/pilot` 拆分为 `backend/` 模块并引入单一版本号文件 `VERSION`；SSE `/api/events` 升级为 RFC 6902 JSON Patch 增量推送，新增轻量 `/api/cmd` 与 `/api/focus` 一键聚焦宿主会话通道，以及 `force_stop_tree` 强制停树控制；新增等待审批态识别、长时静默思考与过度思考占比统计、原生重试倒计时、Schema 漂移监测与 `tests/replay_fixture.py` 确定性回放测试。
  - **前端与原生宿主**：前端拆分为 `ui.html` + `sidecars/pilot/web/` 独立 ES 模块与样式表；原生宿主 `FlowPilotHost` 拆分为多文件 C# `.csproj` 工程，新增多屏拓扑坐标记忆、`activateHost` 焦点激活与审批等待琥珀色贴边视觉状态，移除废弃配置项。
  - **Fast I/O v4、规则瘦身与技能**：`fast_io_grep` 新增自动 `rg`（ripgrep）加速，并在回退 Python 引擎时通过隔离硬超时子进程执行正则检索以防回溯卡死；`fast_io_outline` 新增 `page` 翻页与 `symbol` 代码体下钻，并调整 `.html` 优先输出 `<script>` 符号；精简移除 `fast_io_glob_tree` 冗余参数与无效开关，新增 `skills/fast-io/SKILL.md` 供子代理与蜂群节点直调 `--cli`，`rules/AGENTS.md` 压缩至约 `0.5 KB`。
- **v3.11.3**：修复双屏异 DPI 环境下重启后桌面悬浮窗位置偏移问题——`FlowPilotHost.exe` 在加载期解除 WinForms 隐藏 `ParkingWindow` 跨屏父子关联并拦截失配的 `WM_DPICHANGED` 假放大建议矩形，前端通过宿主预注初始化配置消除首包竞争并缩短拖放落盘防抖。
- **v3.11.2**：适配新版客户端行为与遥测降噪——缓存断崖红标改为连续 `≥ 2` 轮非豁免大输入未命中触发，补齐压缩/切模型/重启/Fork 首轮与长空闲豁免；压降稳态轮询频次，过滤离线远端影子摘要并完善上下文中文分组标签。
- **v3.11.1**：精简 Eager `MCP_TOOLS` Schema 与 `rules/AGENTS.md`，流帧蒸馏裁剪 `executorMetadata` 冗余拷贝，清理遗留死代码并修正静态权限白名单说明。
- **v3.11.0**：全栈稳定性与统计精度大修——修复 `.gitignore` 嵌套规则与 `include_glob` 相对路径匹配、根治 `rev` 自激刷新风暴与连接池泄漏、升级原生宿主置顶与防遮挡策略，并在 `pre_publish_audit.py` 新增跨文件版本同步、源码哈希核验、WebView2 DLL SHA-256 核验与 UTF-16 文本扫描四项门禁。
- **v3.10.x**：陆续上线历史空闲 24 小时近期时间窗、单条隐藏与清空恢复、活跃 `schedule` 定时等待倒计时、`36×36` 最小纯图标与左右贴边隐藏、事件驱动置顶自愈。
- **v3.9.x – v3.8.x**：移除旧版 `hooks.json` 消除每轮启动税，上线 SSE 推送与紧凑载荷、只读监控加手动控流、多屏混合 DPI 虚拟桌面坐标持久化，以及 `≤ 8.8 KB` 零落盘 Eager Fast I/O 三件套。

---

## 本地编译与开源前自检

修改原生悬浮窗源码（`sidecars/pilot/host/*.cs`）后，直接运行构建脚本重新编译：

```powershell
.\scripts\build_host.ps1
```

脚本会先编译自测版运行 `--self-test`，通过后再输出无调试符号、无本机路径残留的生产版 `FlowPilotHost.exe`。

运行确定性后端回放与单元测试：

```powershell
py -3 -S -B tests/replay_fixture.py
```

提交或发版前，建议跑一遍仓库自带的零依赖隐私与版本自检：

```powershell
py -3 -S -B scripts/pre_publish_audit.py
```

它会自动排查密钥字面量、高熵字符串、本机用户路径、真实邮箱、内网 IP、会话 UUID、跨文件版本同步、PE 二进制调试信息及近期 Git 提交邮箱（支持在根目录放一份被 `.gitignore` 忽略的 `.audit-denylist.local` 追加自定义词表），确认输出 `PASS: 0 findings.` 再推送。

---

## 免责声明与开源许可

- **免责声明**：Flow Pilot 是独立开源社区插件，与 Google 或 Antigravity 官方团队无任何隶属或背书关系。所有监控与检索都在本机回环地址（`127.0.0.1`）运行，不会向任何外部服务器上传代码、对话或凭据。部分遥测依赖非公开的本地运行时接口，可能随客户端后续版本变动，请自行按需评估使用。
- **许可证**：本项目源码基于 **MIT License** 开源，见 [`LICENSE`](LICENSE)。随附的微软 WebView2 SDK 运行时组件（`Microsoft.Web.WebView2.Core.dll`、`WebView2Loader.dll`）遵循 **Microsoft WebView2 SDK License**，详见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。
