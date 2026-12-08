# Flow Pilot (`agy-flow-pilot`)

给 **Google Antigravity** 用的轻量化状态监控与本地文件检索插件（Windows / Python 3.10+ / MIT）。

![Flow Pilot 实时胶囊与上下文拆解视图](docs/hud-preview.png)

---

## 为什么写这个插件

日常用 Google Antigravity 开多个任务或跑 `/swarm` 时，有两个挺烦人的小问题：

1. **后台跑成啥样看不到**：切去写别的代码时，很难一眼判断后台是在正常吐字、长时间思考，还是已经卡住了、上下文撑爆或者缓存掉线了。
2. **批量搜代码容易触发落盘**：常规 MCP 返回稍微超过 10 KB，客户端就会把它写成临时文件，Agent 还得再多花一两轮 `read_file` 去读盘，又慢又费上下文。

Flow Pilot 就只做这两件事，而且尽量保持克制——**纯本机 `127.0.0.1` 只读监控**，不改你的全局配置，也不在后台自作主张替你发「继续」。

---

## 主要功能

### 1. 实时状态栏、最小纯图标 & 左右贴边隐藏桌面窗
- **平时不占进程**：默认以 IDE 内嵌侧边栏运行，不开额外桌面进程；想把状态条拉到副屏置顶盯盘时，再一键弹出原生 Windows 胶囊窗（关掉即回收宿主与 WebView2 进程树）。
- **关键状态一目了然**：实时看每个主会话、子代理与 Swarm 节点的 `tok/s` 生成速度、首字与思考耗时、缓存命中率和超时提醒；有子代理在跑时只常驻展示运行中与异常节点，其余不活跃子代理折成 1 行点击展开，全部结束后自动收回到单行汇总条。
- **彻底的 `36×36` 最小纯图标与贴边隐藏**：全部空闲时桌面窗立刻缩成 `36×36` 蓝色波形纯图标（有新任务或告警自动弹回），运行中点左上蓝标也能随时手动缩起（触发卡顿告警仍自动弹开）；拖到左 / 右屏幕外边缘松手自动吸附并缩成 `6×36px` 状态色细条，多屏内接缝绝不误触，鼠标悬停即滑出、拖离边缘即解除。
- **上下文当场拆开看**：直接复用本地流帧数据，不发额外请求就能拆出系统、规则、工具返回、对话历史各自占了多少，以及压缩后预估体积；连续缓存未命中时卡片提前亮黄标。
- **把控制权留给人**：彻底移除了旧版后台自动续跑逻辑，不和客户端原生重试打架；真遇到卡住时，卡片上直接提供 `⏹ 中断步骤` 和 `⚡ 唤醒` 手动按钮。
- **多屏混合 DPI 友好**：原生宿主支持跨屏任意方向拖放（包括不同缩放比屏幕和负坐标副屏），带防误关（拦截误按 `Alt+F4`）和休眠唤醒后自动归位。

### 2. Fast I/O 只读三件套（`≤ 8.8 KB` 零落盘）
- 常规读小文件（`≤ 800` 行或 `45 KiB`）继续走原生并行 `read_file`；只有在做全仓探索、多词检索和大文件看结构时，才由三个常驻 Eager 只读工具接手，输出统一压在 `8.8 KB` 以内直出，不触发客户端写临时文件：
  - `fast_io_grep`：单次最多并发搜 15 个词，带 CRLF 安全正则预筛、AST 静态 ReDoS 拦截与 12s 墙钟超时护栏，支持相对路径 `include_glob` 与精确嵌套 `.gitignore`；每个命中文件先保底给第一条结果，再按剩余预算公平展开，末尾附精确行号方便直接 `read_file`。
  - `fast_io_glob_tree`：感知嵌套 `.gitignore` 的目录树（完整展示 `.exe`/`.png`/`.pdf` 等项目资产），支持子序列模糊找文件。
  - `fast_io_outline`：一次提取最多 30 个文件的顶层符号与行号，支持常见前后端语言以及 JSON、YAML、Vue。
- 纯 Python 标准库实现、零第三方依赖；自带 `--cli` 模式供没有挂载 MCP 的 Swarm Worker 直接调用；内置安全护栏，拒绝扫描裸盘符（如 `C:\`）或整个用户家目录；在设置中关闭 `mcpEnabled` 时自动停止对外暴露工具避免空转。

### 3. 轻量规则集（`rules/AGENTS.md`，约 1.3 KB）
- 精简收敛为三条零冲突高价值规则：文件读写分流与并行批处理、Windows PowerShell 5.1 避坑（禁写 `&&`、跳过 WindowsApps 空 `python` 占位并引导真实 Python 路径），以及「干活时边做边说」的简短进度播报与进度条同步。
- 零 Hook 设计（已彻底移除旧版 `hooks.json`），每轮对话不再冷启动 Python 脚本。

![Fast I/O 零溢盘引擎与轻量化架构](docs/fast-io-overview.png)

---

## 快速安装

环境要求：Windows 10/11、Python 3.10+、Google Antigravity。

```powershell
git clone https://github.com/AZAR1428/agy-flow-pilot.git
cd agy-flow-pilot
.\install.ps1
```

安装脚本会做这几件事：
- 按白名单把运行时必需文件拷贝到 `%USERPROFILE%\.gemini\config\plugins\agy-flow-pilot\`（开发脚本、测试代码和 `docs/` 图片都不会带进插件运行目录）。
- 热更新前自动停掉旧版进程，清理遗留 `__pycache__` 和旧版本残留的 `hooks.json` / `hook_entry.py`，自动探测真实 Python 3.10+ 路径。
- **绝不修改 `~/.gemini/config/config.json`**。

### 可选：为只读 Fast I/O 添加静态权限白名单

`fast_io` 三个工具均已声明 `readOnlyHint: true`，在默认 `Auto` 模式下会自动放行无需人工确认；若你在 `Request Review` 模式下也希望免弹窗放行，可以**手动**在 `~/.gemini/config/config.json`（或权限设置面板）的 Allow 列表里加上：

```json
"mcp(agy-flow-pilot_fast_io/*)"
```

---

## 目录结构

```text
agy-flow-pilot/
├── plugin.json                # 插件清单与元信息 (v3.11.3)
├── mcp_config.json            # fast_io 3 工具 Eager MCP 配置
├── install.ps1                # 白名单安装与无感热更新脚本
├── LICENSE                    # MIT 开源许可
├── THIRD_PARTY_NOTICES.md     # 微软 WebView2 SDK 许可声明
├── assets/
│   └── logo.svg               # 插件图标
├── docs/                      # README 展示图（安装时不会拷贝到运行目录）
├── rules/
│   └── AGENTS.md              # 读写分流、并行批处理、PS 5.1 护栏与进度播报规则 (~1.3 KB)
├── scripts/
│   ├── fast_io_mcp.py         # 零依赖 <=8.8 KB Fast I/O MCP 与 --cli 引擎
│   ├── build_host.ps1         # 宿主编译脚本（先跑自测再出无符号生产二进制）
│   └── pre_publish_audit.py   # 发布前隐私、密钥与 PE 二进制自检脚本
└── sidecars/
    └── pilot/
        ├── sidecar.json       # 侧边栏入口与 -S -B -u 无字节码启动参数
        ├── engine.py          # 本地流订阅、http.client 连接复用与上下文统计
        ├── server.py          # 本地安全网关、SSE /api/events 与悬浮窗监管
        ├── ui.html            # 浅色胶囊前端（支持侧边栏与独立窗双模式）
        └── host/
            ├── FlowPilotHost.cs
            ├── FlowPilotHost.exe
            ├── Microsoft.Web.WebView2.Core.dll
            └── WebView2Loader.dll
```

---

## 近期版本变化

- **v3.11.3**：彻底修复双屏异 DPI 环境下重启后桌面悬浮窗位置偏移问题——`FlowPilotHost.exe` 在 `OnLoad`/`OnShown` 期间解除 WinForms 隐藏 `ParkingWindow` 跨屏父子关联并拦截启动期与失配的 `WM_DPICHANGED` 假放大建议矩形，杜绝副屏右上角启动瞬间被钳制左移（如 140px 漂移）并同步在 `hud_lifecycle.log` 输出 `startup_bounds` 核验日志；前端通过宿主预注 `__FP_INIT_HUD_PREFS__` 消除首包配置前提前触发默认宽度/图标 `resize` 的竞争，并将拖放保存防抖缩至 `150ms` 且在页面关闭前强制 `keepalive` 落盘，确保每次重启精准回到上次桌面位置。
- **v3.11.2**：适配新版客户端行为与遥测降噪——缓存断崖红标（`↓`）改为严格连续 `≥ 2` 轮非豁免大输入未命中触发，后端同步补齐压缩/切模型/服务重启/Fork 分支首轮与长空闲（`≥ 1h`）重建豁免；拆分磁盘结构监听与未建流唤醒信号，压降 `GetAllCascadeTrajectories` 稳态轮询频次约 `85%–90%`；过滤 `offlineRemoteControlCache` 离线远端影子摘要；切换 `fastIo.mcpEnabled` 时异步调用 `RefreshMcpServers` 定向刷新 `agy-flow-pilot_fast_io` 并优化并发窗口温和回退；通用放宽速度自校准夹逼上限、自动清理历史 `hook_state/` 残留目录，并完善上下文抽屉中文分组标签与控流按钮错误提示。
- **v3.11.1**：纯减法轻量化与文档纠偏——精简 Eager `MCP_TOOLS` Schema（`2,207 B → 1,696 B`）与 `rules/AGENTS.md`（`1,857 B → ~1.3 KB`，合计每轮常驻输入净减约 `1 KB`）；`engine.py` 流帧蒸馏裁剪 `executorMetadata` 整包冗余拷贝（单帧减重 `17–56 KB`，仅保留模型识别所需 `plannerConfig` 字段）；彻底移除 `v3.9.0` 已下线的遗留 `fast_io_batch_read` 死代码（源码减重 `~11 KB`）；修正 README 静态权限白名单与 `readOnlyHint` 机制说明。
- **v3.11.0**：全栈深度稳定性、性能与统计精度大修——
  - **Fast I/O 与规则层**：`fast_io_grep` 新增标准库 AST 静态 ReDoS 拦截 + 12s 墙钟超时护栏，彻底修复相对路径 `include_glob`、根锚定与嵌套 `.gitignore`、`DEFAULT_SKIP_DIRS` 误杀 `env`/`target`/`build`/`dist`、`glob_tree` 隐藏二进制资产、`>2MB`/4000 文件静默截断及 `bool("false")` 强转；`serve_stdio` 异常必回 JSON-RPC Error 并排空超限帧；`mcpEnabled=false` 时不再暴露失效工具；精简 `rules/AGENTS.md` 去除重复英文与 `&&` 冲突。
  - **遥测引擎与 LS 保护**：根治 `rev` 19–41 次/秒自激刷新风暴（`state_fp` 剔除墙钟衰减浮点 TPS + 流帧 `250ms` 合并 + 前端 SSE 250ms 节流）；修复 `_init_conn_sem` 超时无锁穿透、`_large_frame_lock` 包裹阻塞 socket 读、冷探测 `1.5s` 超时永久 `context=0` 毒化与冷历史子代理批量探测风暴；修复 `cacheMissStreak` 同轮不回滚、`idx:*`/`st:*` 键分裂双计、`retryInfos[].chatModel` 丢失、`>512` 轮乱序折叠与 `rawGroups[:8]` 截断；修复 Claude 思维链混入 `responseOutputTokens` 毒化 `model_calibration.json` 至 `2.40x`（启动自动清洗）；消除非幂等唤醒/中断 RPC 重试与超时双发，改用有界 RPC 连接池杜绝短命线程套接字泄漏。
  - **原生宿主、前端与工程门禁**：`FlowPilotHost.exe` 升级为偏强势置顶（放行系统菜单/右键弹窗/截图遮罩/任务栏/Alt-Tab/全屏独占，压制普通第三方置顶窗，同句柄反压指数退避防闪烁，修复 160ms 复查被节流吞掉、`Win+D` 抢焦点与 WebView 无限重载）；修复 `ui.html` 精简载荷下空闲图标/列表点击展开失效（B11）与精简切完整首帧闪烁；修复 `server.py` `nodes/*.json` 死节点永久不清理并增加 SSE 连接上限与写超时；加固 `install.ps1` 原子写配置/停机/旧文件清理，并为 `pre_publish_audit.py` 新增跨文件版本同步、源码哈希构建一致、WebView2 DLL SHA-256 锁定与 UTF-16 文本扫描四项硬门禁。
- **v3.10.6**：彻底加固 Windows 10/11 置顶稳定性——将 Z-order 遮挡遍历上限放宽至 `2048` 并过滤 `DWMWA_CLOAKED` 隐身 UWP 窗，防止后台隐藏窗口导致提前漏判；改用 `HWND_NOTOPMOST → HWND_TOPMOST → HWND_TOP` 无焦点强制重排穿透 DWM 缓存；补齐前台切换后 `160ms` 二次复核与 `Win+D`（`WorkerW`）自动浮出；为贴边细条增加跨 DPI 保护与 1.5s 失踪即愈，并在本机 `hud_lifecycle.log` 记录节流后的置顶诊断轨迹。
- **v3.10.5**：彻底修复桌面悬浮窗与贴边细条偶尔被其他窗口顶掉、失去置顶的问题——新增系统前台窗口切换监听（`EVENT_SYSTEM_FOREGROUND`）与 2.5s 轻量 Z-order 遮挡巡检，仅在真正丢失 `WS_EX_TOPMOST` 或被实心窗口覆盖时无焦点重申置顶（自动跳过 `WS_EX_TRANSPARENT` 透明浮层、右键菜单、输入法与开始菜单，避免闪烁与冲突）；同步消除拖拽/缩放落位时 `SWP_NOZORDER` 导致的置顶滞后。
- **v3.10.4**：历史空闲列表新增 **24 小时近期时间窗**（超过 24 小时的陈年已结束对话不再刷屏）与**清空时间水位线（`clearIdleBeforeTs`）**，点「清空全部」一次性清空所有历史空闲不再顺位顶补，后续重新活跃或点设置「恢复全部」均可即时还原。
- **v3.10.3**：历史空闲列表新增每行 `✕` 单个隐藏与「清空全部」按钮（仅在 Flow Pilot 列表内持久化隐藏，绝不触碰 Antigravity 原始对话记录）；已隐藏的会话若之后重新进入运行或告警态会自动恢复显示，设置抽屉按需提供「恢复全部」入口。
- **v3.10.2**：在 `rules/AGENTS.md` 集成跨 Shell 安全的 `Work Efficiently` 批处理并行规则（兼容 Windows PS 5.1），避免串行单次工具调用反复重发上下文；修复冷启动 `maxExact` 持久化与切模型时的上下文分母滞后、支持上下文显式清零与未探测占位（`-- / 512k`），并在上下文抽屉中展示官方原生细分组（`Rules / Skills / Subagents / MCP Tools` 等）。
- **v3.10.1**：将主会话与非监控子代理中未取消、非守护（`IsDaemon != true`）的活跃 `schedule` 定时等待纳入 `RUNNING` 活跃状态（支持实时倒计时 `⏱ 定时等待 <剩余> ▾` 与抽屉详情，自动排除 `swarm_monitor` 内部定时器和常驻守护 Cron），避免任务等待定时唤醒期间被 `idleAutoIcon` 提前收成小图标。
- **v3.10.0**：新增三项轻量交互——有活跃子代理运行时将不活跃子代理折成 1 行点击展开、全部结束自动收起；桌面悬浮窗新增 `36×36` 最小纯图标模式（全部空闲立刻缩起、点左上蓝标手动切、新任务与卡顿告警自动弹回）；新增左 / 右屏幕外边缘自动贴边隐藏（多屏内接缝不误触，隐藏为 `6×36px` 状态细条，悬停滑出、告警滑出、拖离即解除）。
- **v3.9.1**：在 `rules/AGENTS.md` 集成「边做边说」简短进度播报与原生进度条同步规则；对齐 `fast_io_mcp.py` 版本号与构建脚本动态版本读取。
- **v3.9.0**：大幅瘦身提速——移除 `hooks.json` 消除每轮启动税；新增 SSE `/api/events` 推送与 `?compact=1` 紧凑载荷；`fast_io_grep` 加入 CRLF 安全正则预筛提速约 6×，MCP 收敛为 3 个核心工具；默认开启内嵌侧边栏、桌面悬浮窗改为按需弹出；宿主取消 8 秒置顶轮询改为事件驱动，并从生产二进制中剔除自测代码（缩至 `67.5 KB`）。
- **v3.8.3**：移除后台自动续跑与自动中断逻辑，回归纯只读监控 + 手动按钮控制。
- **v3.8.2**：修复重试告警残留与假计时问题，完善子代理/Swarm 生命周期与 SQLite WAL 写入感知。
- **v3.8.1**：修复多屏与混合 DPI（如 `150% ↔ 100%`）跨屏拖拽卡边与回弹问题，改用虚拟桌面物理坐标持久化。
- **v3.8.0**：Fast I/O 全面切换为 `≤ 8.8 KB` 零落盘与官方 Eager 注册，新增多词并发检索、30 文件骨架提取与 `--cli` 直调；上线卡片级缓存失效提示与上下文占比抽屉。

---

## 本地编译与开源前自检

如果你修改了原生悬浮窗源码 `FlowPilotHost.cs`，请直接跑构建脚本重新编译：

```powershell
.\scripts\build_host.ps1
```

脚本会先编译临时自测版跑完 `--self-test`，通过后再以 `/optimize+ /debug-` 输出无调试符号、无本机路径残留的生产版 `FlowPilotHost.exe`。

提交或发版前，建议跑一遍仓库自带的零依赖隐私自检：

```powershell
python -S -B scripts/pre_publish_audit.py
```

它会自动排查密钥字面量、高熵字符串、本机用户路径、真实邮箱、内网 IP、会话 UUID、PE 二进制调试信息及近期 Git 提交邮箱（支持在根目录放一份被 `.gitignore` 忽略的 `.audit-denylist.local` 追加自定义词表），确认输出 `PASS: 0 findings.` 再推送。

---

## 免责声明与开源许可

- **免责声明**：Flow Pilot 是独立开源社区插件，与 Google 或 Antigravity 官方团队无任何隶属或背书关系。所有监控与检索都在本机回环地址（`127.0.0.1`）运行，不会向任何外部服务器上传代码、对话或凭据。部分遥测依赖非公开的本地运行时接口，可能随客户端后续版本变动，请自行按需评估使用。
- **许可证**：本项目源码基于 **MIT License** 开源，见 [`LICENSE`](LICENSE)。随附的微软 WebView2 SDK 运行时组件（`Microsoft.Web.WebView2.Core.dll`、`WebView2Loader.dll`）遵循 **Microsoft WebView2 SDK License**，详见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。
