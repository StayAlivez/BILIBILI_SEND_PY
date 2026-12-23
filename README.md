# BiliGo

B 站直播弹幕、直播观看与视频下载工作台（Windows）。

基于 **Python 3.15.2 + PySide6**，B 站粉蓝配色；发布版是免安装压缩包，解压后双击 `BiliGo.exe` 即用，已内置 Python、PySide6、ffmpeg、yt-dlp 和二维码依赖，不需要安装任何环境，也没有 bat 脚本。

## 下载

前往 Releases 下载最新 `BiliGo_v3.0.0_win64.zip`：

**https://github.com/StayAlivez/BILIBILI_SEND_PY/releases**

- 解压后得到 `BiliGo/BiliGo.exe` 和 `_internal` 依赖目录，双击 `BiliGo.exe` 直接打开
- 配置 `config.json`、日志 `logs/`、下载 `downloads/`、缓存 `cache/` 都生成在 `BiliGo.exe` 同目录，整个文件夹可拷贝带走
- 仅支持 Windows 10 / 11 64 位
- 当前版本 v3.0.0

> 从旧版升级：把旧 `config.json` 放到新版 `BiliGo.exe` 旁边，首次启动会自动迁移并备份为 `config.json.v2.bak`。

## 功能

- **多任务**：左侧任务栏管理多个直播间 / 账号，每个任务独立 Cookie、房间、间隔、颜色、位置、内容来源和消息库。
- **即时编辑**：任务名、房间号、发送间隔等修改即时生效，防抖保存，字段旁内联校验。
- **Cookie 状态机**：区分未填写 / 格式错误 / 未验证 / 验证中 / 已登录 / 已失效 / 网络失败；切换任务自动显示对应任务状态。
- **扫码登录**：点击「扫码登录」，用哔哩哔哩手机客户端扫码，自动写入并验证当前任务 Cookie。
- **权限检测**：读取账号在直播间的可用颜色和模式，顶部 / 底部 / 彩色不可用时自动提示并回退。
- **消息库**：每个任务独立消息 JSON，自动保存，支持权重、表情、导入导出、另存为和发送选中。
- **弹幕池 / 说书人 / 复读机**：权重或均匀随机、小说分段顺序朗读并记忆进度、按间隔统计高频弹幕自动复读。
- **直播间专属表情**：按直播间拉取并缓存图片，显示可用 / 锁定与解锁条件，可加入消息库或保存整个表情包。
- **直播观看**：内置播放器直接看当前任务直播间，支持音量、全屏（双击或按钮，Esc 退出）和浏览器打开。
- **直播间弹幕**：实时刷新、搜索过滤、双击 / 按钮复读 (+1)、导出 CSV。
- **B 站视频下载**：粘贴 BV / av / b23.tv 链接下载视频，支持最高画质自动合并、1080P / 720P / 480P 和仅音频 MP3，实时速度 / 进度 / 取消。
- **单条弹幕**：自定义文字或表情立即发送；可拼文字的表情支持「表情 + 文字」；可发送一条测试。
- **隐私**：Cookie 默认打码显示，可关闭保存；日志不写 Cookie 和完整 UID。

### 弹幕字数上限

B 站普通账号单条弹幕上限通常为 20 字，UL20 及以上账号可发送 30 字。程序按 **30 字**做硬上限、20 字给出黄色提示，超过 30 字禁止提交；说书人每段默认 20 字，可调至 30 字。若普通账号发送 21–30 字被 B 站拒绝，日志会显示接口原因，属于账号权限限制。

## 使用

1. 解压 `BiliGo_v3.0.0_win64.zip`，双击里面的 `BiliGo.exe`（不要单独移动 exe，需保留同目录 `_internal`）。
2. 左侧「新建任务」，在顶部填写任务名和房间号。
3. 在「发送」页粘贴 Cookie 或点「扫码登录」，稍等状态变为「已登录」；可点「检测直播间 / 权限」拉取主播、标题和可用颜色/位置。
4. 选择内容来源（弹幕池 / 说书人 / 复读机），配置间隔等参数。
5. 点击右上角「▶ 开始发送」；也可在「直播观看」页内直接观看当前直播间，在「视频下载」页下载 B 站视频。

## 开发

本地开发、测试、打包统一使用项目根目录的 `runtime/`（固定 Python 3.15.2，不提交 git）。

```powershell
# 1. 生成内置 runtime（下载 Python 3.15.2 embeddable、安装全部依赖、提取 ffmpeg）
py -3.15 tools/prepare_runtime.py --proxy http://127.0.0.1:7897

# 2. 直接使用内置运行时启动
runtime\python.exe main.py
runtime\python.exe main.py --cli

# 3. 运行测试
runtime\python.exe -m unittest discover -s tests -v

# 4. 打包免安装版并生成发布压缩包
runtime\python.exe tools/build_exe.py
# 输出 dist\BiliGo\BiliGo.exe 与 dist\BiliGo_v3.0.0_win64.zip
```

- 本地没有 Python 3.15 时，先生成 runtime 的机器仍需一个 Python 3.15 仅用于解压 wheel / 下载；生成完成后运行、测试、打包与最终用户都只依赖 `runtime/`。
- 运行时依赖清单见 `tools/requirements-runtime.txt`；`runtime/` 与 `.cache/`、`.build/`、`dist/` 均不提交。

### 目录

```
BiliGo/
├── main.py                 # 入口：PySide6 界面 / --cli
├── biligo/
│   ├── config.py           # v3 配置模型、旧配置迁移、路径解析
│   ├── controller.py       # 不依赖 Qt 的控制器：任务 / Cookie / 消息库 / 下载 / 后台事件
│   ├── auth.py             # Cookie 状态机与真实登录验证
│   ├── client.py           # B 站接口：弹幕、权限、表情、历史弹幕、二维码登录、直播流
│   ├── runner.py           # 发送线程
│   ├── sources.py          # 弹幕池 / 说书人 / 复读机来源
│   ├── messages.py / novel.py / emoticons.py
│   └── ui/                 # PySide6 界面：主题、组件、七个功能页与弹窗
├── messages/               # 默认消息库
├── assets/                 # 应用图标
├── tools/                  # prepare_runtime / build_exe / publish_release
├── tests/                  # 单元测试
└── docs/                   # 发布说明与截图
```

## 注意

- 顶部 / 底部弹幕和彩色弹幕通常需要舰长 / 房管身份，程序只检测和自动回退，不能绕过。
- 直播观看与视频下载同样受 B 站账号身份限制；1080P 以上清晰度通常需要大会员。
- 发送太快会被限流（`10031` / `-509`），建议发送间隔 ≥ 10 秒。
- 多账号同时发送时请自行控制频率，账号风险自负；仅供个人学习使用。
- 可拼文字的表情按「[触发词] 文字」发送；不可拼的表情只能单独发送，界面会自动禁用文字框。
