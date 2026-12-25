# BiliGo 4.0 · B 站直播助手 / 录播工作台

> BILIBILI_SEND 重构升级：从“发弹幕小工具”进化为直播全链路桌面工作台。
> **零第三方 Python 运行库**，仅内置 ffmpeg；界面由系统自带 Edge 应用窗口渲染。

当前版本：**v4.0.5** · 更新说明见 [`docs/release-v4.0.5.md`](docs/release-v4.0.5.md)（v4.0.4：[`docs/release-v4.0.4.md`](docs/release-v4.0.4.md)，v4.0.3：[`docs/release-v4.0.3.md`](docs/release-v4.0.3.md)，v4.0.2：[`docs/release-v4.0.2.md`](docs/release-v4.0.2.md)，v4.0.1：[`docs/release-v4.0.1.md`](docs/release-v4.0.1.md)，v4.0.0：[`docs/release-v4.0.0.md`](docs/release-v4.0.0.md)）

---

## 为什么包体反而更小了？

v4.0.0 增加了录播、弹幕工坊、视频下载、订阅追更、OBS 叠加层、扫码登录等大量功能，但依赖做了彻底审计与替换：

| 项目 | v3.0.0 | v4.0.0 |
|---|---|---|
| 发布压缩包 | 108.6 MB | **48.4 MB（-55%）** |
| 免安装目录 | 272 MB | **126 MB** |
| 第三方 Python 运行库 | PySide6 + QtMultimedia + yt-dlp + qrcode 等 | **0 个（纯标准库）** |
| 内置 native 依赖 | ffmpeg + 112 MB Qt | **仅 ffmpeg（100.5 MB）** |
| 界面 | PySide6/Qt 控件 | 本地 HTML/CSS/JS + Edge `--app` 应用窗口（Win10/11 自带） |

- 删除 PySide6（-316 MB 安装体积 / -112 MB 成品）、yt-dlp 及其依赖、qrcode Python 包；
- 视频下载改为 **B 站原生 API（view / playurl DASH）+ ffmpeg**；
- 直播实时弹幕改为 **纯标准库 WebSocket 客户端**（WBI 签名 + zlib 协议解析），gethistory 仅作兜底；
- 界面改为本地 HTTP 服务 + SSE 实时事件 + 原生 ES Module 前端（无打包、无框架）；二维码与 HLS 播放仅两个静态 JS 文件（约 550 KB）。

---

## 下载与运行

发布页下载 `BiliGo_v4.0.5_win64.zip`：**https://github.com/StayAlivez/BILIBILI_SEND_PY/releases**

1. 解压到任意位置（支持中文和空格路径）；
2. 双击 `BiliGo.exe`，自动启动本地服务（默认 `127.0.0.1:17310`，被占用时自动顺延）并打开应用窗口；
3. 首次启动会在同目录生成 `config.json`、`logs/`、`data/`、`downloads/`、`recordings/`、`cache/`、`messages/`，整个文件夹可拷走。

环境要求：Windows 10/11 x64，系统自带 Microsoft Edge（用于 `--app` 桌面窗口）。精简系统缺少 Edge 时会回退到默认浏览器打开本地界面，功能不受影响。

> 从旧版升级：直接把旧 `config.json` 放到 `BiliGo.exe` 同目录。v4 首次启动自动迁移并备份旧配置为 `config.json.v3.bak`（v2/v1 同样兼容），任务 Cookie、消息库、说书人进度保留。

---

## 功能总览

| 页面 | 能力 |
|---|---|
| **工作台** | 直播画面内嵌播放（HLS 本地代理、hls.js、音量/暂停/全屏/重连/弹幕浮层）、实时弹幕聊天与单条发送、本轮/历史发送状态、Cookie 状态、录播/下载概览、最近发送、快捷入口 |
| **发送中心** | 弹幕池（按权重/完全随机/避免重复）、说书人（5–30 字切分与断点续读）、复读机（窗口内最高频）；发送间隔滑杆与数字输入即时生效、颜色色板/自定义、字号、滚动/底部/顶部位置、账号权限提示、单条速发（支持直播间表情） |
| **消息库** | 每任务独立消息文件；列表 + 编辑器、权重、搜索、新增/修改/删除、导入合并 JSON、导出、自动防抖保存与状态提示；空消息库可正常保存 |
| **弹幕工坊** | 当前直播间 WebSocket 实时采集；密度面积曲线（可悬停）、高频词云、高能时刻、活跃发言榜、最新弹幕；导出 CSV / SRT / JSON；高频词与高能样本一键加入消息库 |
| **录播中心** | 监听开播 + 自动录播（开播自动录、下播自动停）、原画/蓝光/超清/高清/流畅、手动录制/分段时长；活跃录制实时大小/时长/分段；录制历史回放（分段切换、弹幕同步浮层、高能时刻跳转、密度时间轴） |
| **直播弹幕** | 工作台内实时弹幕流：匿名即可通过 WebSocket 接收；可复读选中弹幕（需有效 Cookie） |
| **下载追更** | 粘贴 BV / av / 视频链接 / b23.tv 短链 / 合集链接；解析标题、封面、分 P；选择多 P、最高画质/1080P/720P/480P 或仅音频 MP3；队列进度/速度/ETA/取消/打开文件；合集与多 P 视频订阅追更（首次订阅自动标记历史避免重复下载） |
| **表情库** | 按当前任务 Cookie 拉取直播间表情包与可用权限；图片缓存；表情预览、单独发送、加入消息库、导出表情包 |
| **账号与设置** | 账号库（多账号保存、绑定任务、Cookie 验证、扫码更新/新增）；全局设置（保存 Cookie、超时、弹幕间隔、监控间隔、录播分段时长、录播目录）；OBS 叠加层地址复制/预览；迷你窗入口；关于信息 |
| **运行日志** | SSE 实时日志终端，级别筛选、搜索、自动滚动、下载日志文件 |

其他入口：

- **扫码登录**：顶栏 Cookie 胶囊或账号页触发，B 站 App 扫码后自动写入 Cookie、保存账号并验证；
- **迷你控制窗**：`BiliGo` 内一键打开 480×310 小窗，支持切换任务、启停、录制、单条发送；
- **OBS 叠加层**：`/overlay?task=<任务ID>` 透明背景卡片，显示任务状态与最近发送弹幕，适合 OBS 浏览器源 1920×1080；
- **命令面板**：`Ctrl + K` 搜索页面、任务与常用动作；
- **CLI 模式**：`BiliGo.exe --cli` 不打开界面直接运行当前任务（控制台输出），`--web-only` 只启动本地服务并打印地址，`--port` 指定端口，`--version` 查看版本。

---

## 界面预览

| 工作台 · 直播 + 实时弹幕 | 弹幕工坊 · 密度 / 词云 / 高能 |
|---|---|
| ![工作台](docs/v4-overview.png) | ![弹幕工坊](docs/v4-workshop.png) |
| **录播回放 · 弹幕同步** | **发送中心 / 账号设置** |
| ![回放](docs/v4-replay.png) | ![设置](docs/v4-settings.png) |

---

## 技术架构

```text
BiliGo.exe (PyInstaller onedir)
├─ _internal/
│  ├─ ffmpeg.exe                 录播分段 / DASH 合并 / MP3 转码
│  ├─ python315.dll & stdlib     零第三方 Python 运行库
│  └─ biligo/
│     ├─ web/                    原生前端（HTML/CSS/JS，无构建步骤）
│     └─ *.pyc                   biligo 核心
└─ config.json / data / recordings / downloads / logs / cache（运行后生成）

biligo/
├─ server.py       本地 HTTP 服务：静态资源、JSON API、SSE、HLS 代理、Range 媒体、日志广播、心跳自动退出
├─ launcher.py     查找 Edge 并以独立配置目录的 --app 窗口启动；找不到则回退浏览器
├─ controller.py   应用控制器：任务/账号/Cookie 状态机/发送/消息库/表情/历史/扫码/权限/事件泵
├─ live_ws.py      纯标准库 B 站直播弹幕 WebSocket 协议（WBI、TLS、zlib、心跳、重连）
├─ recorder.py     开播监控、ffmpeg 分段录播、弹幕采集器、录制归档与回放数据
├─ downloader.py   B 站原生 DASH 下载器（多 P / 音频 MP3）与合集/多 P 追更订阅
├─ db.py           SQLite 数据层（弹幕归档、录播、订阅、发送记录、下载历史）
├─ workshop.py     弹幕分析：密度分桶、高能窗口、高频词、活跃榜、CSV/SRT 导出
├─ client.py       B 站 API 客户端：登录/房间/弹幕/表情/扫码/直播流/视频/合集/WBI
├─ runner.py / sources.py / messages.py / novel.py   发送线程与三类内容来源
├─ config.py       v4 配置模型、迁移与账号库
└─ web/            index.html / overlay.html / css / js / vendor（hls.min.js, qrcode.min.js）
```

- 所有后台任务通过 `controller._events` 汇聚到 SSE，前端按事件类型增量刷新，不依赖整页轮询。
- 本地服务只监听 `127.0.0.1`；窗口关闭后心跳超时自动退出并清理 Edge 子进程。

### 数据位置（均在 `BiliGo.exe` 同目录）

| 路径 | 内容 |
|---|---|
| `config.json` | 任务、账号库、全局设置（Cookie 明文，可关闭保存） |
| `data/biligo.db` | 弹幕归档、录播记录、订阅、发送明细、下载历史 |
| `recordings/` | 录播分段 MP4（按任务/时间会话分目录） |
| `downloads/` | 视频 MP4 / 音频 MP3 |
| `messages/` | 默认弹幕消息库 |
| `logs/` | `biligo.log` 轮转日志 |
| `cache/` | 表情图片、下载临时文件、Edge 应用窗口独立配置目录 |

---

## 开发与构建

本地开发使用根目录 `runtime/`（固定 Python 3.15.2，不提交 git，约 133 MB，由脚本重建）：

```powershell
# 1. 重建最小 runtime（Python 3.15.2 + PyInstaller + ffmpeg）
py -3.15 tools/prepare_runtime.py --force --proxy http://127.0.0.1:7897

# 2. 运行
runtime\python.exe main.py                # 正常桌面模式（Edge 应用窗口）
runtime\python.exe main.py --web-only     # 仅本地服务，终端打印地址
runtime\python.exe main.py --port 18990   # 指定端口

# 3. 运行全部测试（127 项，不访问真实网络）
runtime\python.exe -m unittest discover -s tests

# 4. 打包免安装目录与发布 zip
runtime\python.exe tools/build_exe.py
# 输出 dist\BiliGo\BiliGo.exe 与 dist\BiliGo_v4.0.5_win64.zip

# 5. 发布 GitHub Release（需要 GitHub 凭据）
py -3.15 tools\publish_release.py --tag v4.0.5 ^
  --asset dist\BiliGo_v4.0.5_win64.zip --notes docs\release-v4.0.5.md --proxy http://127.0.0.1:7897
```

说明：

- 打包时 `--add-data` 同时内置 `messages/` 与 `biligo/web/`；`--add-binary` 内置 `ffmpeg.exe`。
- `runtime/`、`dist/`、`.cache/`、`tests/.tmp/`、`.build/` 已在 `.gitignore` 中忽略。

---

## 设计说明与边界

- **直播实时弹幕**：优先 WebSocket（匿名可用、无需 gethistory 非空）；若接口临时不可用自动回退历史接口轮询。录制直播时会自动把弹幕写入 SQLite 供回放同步。
- **录播**：使用 FLV 直播流 + ffmpeg `-c copy` 分段 MP4，停止时通过 stdin `q` 优雅收尾；依赖网络与主播直播流可用性。录制分段时长在「账号设置」修改（5–720 分钟）。
- **视频下载**：清晰度上限取决于 Cookie 对应账号（未登录约 480P，登录后 1080P，大会员支持更高）；仅支持 B 站普通视频/分 P/合集；番剧、付费课程等不在范围内。
- **追更订阅**：当前支持合集（`ugc_season`）与多 P 视频。B 站 UP 主投稿列表接口风控严格（WBI 触发 412/-352），因此未做 UP 主全投稿订阅；合集与多 P 订阅使用稳定公开接口，首次订阅默认标记现有内容，只追新。
- **弹幕上限**：按 30 字硬上限校验，普通账号超过 20 字黄色提示（实际上限取决于账号等级，UL20+ 可到 30 字）；说书人默认每段 20 字，可调至 30 字。
- **Cookie 安全**：Cookie 明文保存在本机 `config.json`；关闭“保存 Cookie”后写盘时会剔除任务与账号库里的 Cookie；切勿分享配置文件。
- **账号风控**：发送过快会触发限流（10031 / -509 / -352 等），建议发送间隔 ≥ 10 秒；仅供个人学习使用，账号风险自负。

---

## 测试

- 98 项单元测试覆盖：Cookie 状态机与扫码解析、权限错误码、配置 v4 与旧版迁移、账号传播、任务同步、消息库、表情、发送 runner、原生下载选流/任务流、弹幕工坊分析、SQLite 数据层、WebSocket 协议解包、录制详情/分段扫描、本地服务器 API（含 Range 媒体、路径安全、HLS 域名校验）。
- 另通过 Playwright（仅开发机测试依赖，不进入安装包）做过真实浏览器验收：界面 9 页渲染与交互、扫码弹窗、消息库、工坊图表、真实直播 HLS 播放、原生视频/MP3 下载、真实录播 + 弹幕回放、EXE 解压到中文路径后的启动与核心链路。

---

## 许可与声明

本项目仅供个人学习、研究与自用；请遵守哔哩哔哩用户协议与相关法律法规，不要用于刷屏、骚扰、商业推广或任何违规用途。
