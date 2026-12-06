# 戏语 Xiyu · 工程笔记

> 这份文档给"接手的人"看：项目怎么长的、东西放在哪、改完怎么发出去、坑在哪。
> 最后更新：2026-11-29

---

## 1. 这是个什么项目

戏语（Xiyu）是个本地跑的 AI 角色扮演聊天工具，同一套功能做了三端：

| 端 | 技术栈 | 源码位置 |
| --- | --- | --- |
| Windows / Linux / macOS | Python 3.9 + Tkinter | `main.py`、`xiyu_core/`、`xiyu_ui/` |
| Android | Java 原生（单个 Activity） | `android/app/src/main/java/com/xiyu/chat/MainActivity.java` |
| iOS | SwiftUI | `ios/Sources/ChatView.swift`、`ios/Sources/XiyuApp.swift` |

统一版本号 **1.0.0**，仓库 <https://github.com/damonuse/XiyuChat>（public，MIT）。

三端共用的核心概念：

- **角色（Actor）**：`name` 名字、`greeting` 开场白、`persona` 人设、`world` 个人世界背景。
- **会话（Session）**：`type` 是 `single` 单聊 / `group` 群聊，`members` 是角色 id 列表，`messages` 是消息流，`world` 只有群聊用——见第 4 节。
- **消息（Message）**：`role` 是 `user` / `character`，`speaker` 说话人名字，`content` 正文。

---

## 2. 目录速查

```
D:\XiyuChat\
├─ main.py                     入口，桌面端
├─ xiyu_core\
│   ├─ engine.py               提示词拼装 + 请求大模型（build_system / build_messages）
│   ├─ paths.py                数据目录解析（可配置、可迁移）
│   └─ storage.py              角色/会话读写
├─ xiyu_ui\
│   ├─ app.py                  主窗口、会话列表、聊天区
│   ├─ dialogs.py              角色编辑、新建群聊、导入 JSON
│   └─ terms.py                用户协议（按版本弹一次）
├─ android\                    Gradle 工程，单 Activity
├─ ios\                        XcodeGen 工程（project.yml）
├─ installer\                  安装向导
├─ .github\workflows\build.yml 三端构建 + 自动发 Release
├─ release\RELEASE_NOTES.md    Release 正文草稿（注意：这个文件不在仓库里）
└─ docs\PROJECT_NOTES.md       本文件
```

---

## 3. 群聊的设定规则（重要）

群聊的提示词是**分层的**：

1. 全局规则（用户在设置里填的 `global_prompt`）
2. **世界背景** —— 群聊只认 `Session.world` 这一份；角色自己的 `world` 在群聊里**不生效**
3. 你的身份 —— 当前角色的 `name` + `persona`
4. 同场角色 —— 其他成员的名字和一句话人设
5. 输出格式规范（台词正文，动作神态用全角括号）

冲突时**以世界背景为准**，这一句会明确写进 system prompt，避免各角色各说各的世界导致跑题。

单聊不受影响，仍旧用角色自己的 `world`，为空才退回全局世界。

代码位置：
- 桌面端 `xiyu_core/engine.py` → `build_system(character, config, others, is_group, memory_text, scene)`
- Android `MainActivity.java` → `buildSystem(JSONObject c)` 的群聊分支
- iOS `ChatView.swift` → `Store.buildSystem(_:session:)`

---

## 4. 数据存在哪

### 桌面端
数据目录可配置（`xiyu_core/paths.py`），默认在用户数据目录下。结构大致：`characters.json`、`sessions.json`、`memory/<会话>.md`、`terms.json`。

### Android
`SharedPreferences` 存 `characters` / `sessions` 两个 JSON 字符串，键名与桌面端一致。

### iOS（2026-11-29 改过，重点看）
原来的实现是把整份 JSON 塞进 `UserDefaults`。群聊里每条消息都要全量序列化一次，聊久了整份 JSON 能到几 MB，`UserDefaults` 写这么大的字符串会失败或被系统丢掉，表现出来就是"群聊聊了一会儿，重启后记录回退了"。现在的做法：

- 数据写到沙盒文件：`Application Support/Xiyu/actors.json`、`Application Support/Xiyu/sessions.json`
- 写入用 `Data.write(to:options:.atomic)`，原子替换
- `didSet` 里不再直接写盘，而是 `scheduleSave()` 合并成 0.5 秒一次的延迟写
- `Store.saveNow()` 在进入后台时由 `scenePhase` 兜底调用一次
- 启动顺序：先读文件 → 读不到再读旧的 `UserDefaults`（老数据自动迁移）→ 文件写失败才退回 `UserDefaults`

另外两个老问题的修法：

- **默认角色删了又复活**：`Store.init` 里 seeding 前检查 `UserDefaults` 的 `seeded` 标记，种完立刻写 `seeded`。
- **会话还在但角色没了**：`repairOrphans()` 按会话消息里出现过的 `speaker` 名字，把缺失的 Actor 按原 id 补回来。
- **容错解码**：`decodeList` 整份解不出就逐条用 `JSONSerialization` 救；`Actor` / `Message` / `Session` 都写了自定义 `init(from:)`，缺字段用默认值。

---

## 5. 导入 JSON

三端都支持**粘贴**和**选文件**两种方式：

- 角色批量：`{"characters": [...]}`、`{"roles": [...]}`，或者直接一个数组
- 群聊：`{"world": "…", "characters": [...]}` —— 一次把世界和成员都建好
- 字段可以写英文（name / greeting / persona / world），也可以写中文（名字 / 开场白 / 人设 / 设定 / 世界 / 背景）
- 外面套 ```` ```json ```` 代码块也能认

入口：
- 桌面端：`＋ 创建角色` → 粘贴 JSON / 从文件导入；群聊窗口里是"粘贴 JSON 加成员" / "从文件加成员"
- Android：角色管理 → 导入 JSON；新建群聊时有"导入 JSON（角色 + 世界背景）"
- iOS：角色页右上"导入 JSON"；新建群聊时有同名的按钮

---

## 6. 打包与发布

构建在 GitHub Actions 上跑，`.github/workflows/build.yml` 一次出全部产物：

- Windows：`windows-x64` / `x86` / `arm64` 绿色包 + `XiyuSetup.exe` / `XiyuSetup-x86.exe`
- Linux：`linux-x64` / `linux-arm64` tar.gz
- macOS：`macos-arm64` / `macos-x64` dmg
- Android：`arm64-v8a` / `armeabi-v7a` / `x86` / `x86_64` / `universal` 五个 apk
- iOS：未签名 `ipa`（没有 .p12 和描述文件，签不了）

本机打 Windows 包用的 Python：

- x64：`D:\Program Files (x86)\Microsoft Visual Studio\Shared\Python39_64\python.exe`（3.9.13，用前先 `Remove-Item Env:PYTHONNOUSERSITE`）
- x86：`C:\Users\ASUS\Doubao\py39x86\python.exe`

**CI 什么时候跑**：`build.yml` 只在推 `v*` tag 或手动 dispatch 时触发，普通 push 到 main 不会编译。改完代码要重出安装包，就去 `https://github.com/damonuse/XiyuChat/actions/workflows/build.yml` 点右上 `Run workflow`（选 main）。跑完会覆盖现有 Release `v1.0.0` 的资产，Release id 和正文都不变。

---

## 7. 代码怎么提交

**现在走 SSH，可以直接 `git push`（2026-11-29 修好）。**

- 本机密钥：`C:\Users\ASUS\.ssh\id_ed25519`，公钥已加到 GitHub 账号（Title `DESKTOP-WIN asus`）
- 远端固定成：`git remote set-url origin ssh://git@github.com/damonuse/XiyuChat.git`
  - **必须用 `ssh://` 这种写法**。`~/.gitconfig` 里有一条 `url.https://github.com/.insteadof=git@github.com:`，用 `git@github.com:owner/repo` 会被悄悄改回 https，然后报 TLS 断连
  - `~/.gitconfig` 里还有 `core.sshcommand=ssh.exe ... -o IdentityFile=none`，会废掉密钥；本仓库已用 `git config core.sshCommand ssh` 覆盖
- 推送：`cd D:\XiyuChat; git commit -m "..." ; git push`
- 读操作照旧可用：`git ls-remote`、`git fetch`、`api.github.com`

**加 SSH key 的坑**：GitHub 加 key 要 sudo 模式，会要求邮件验证码（8 位，15 分钟）。点 "Verify via email" 会把上一封码作废，所以流程是：点 Verify via email → 立刻去 Gmail 取最新那封 → 回来填，别中途再点一次。

**网页提交（已废弃）**：`C:\Users\ASUS\Doubao\gh\push.ps1` 那套在 `/edit/main/<path>` 里粘全文再点 Commit 的流程会报 `There was an error committing your changes: File could not be edited`，别再用。

其他脚本：`C:\Users\ASUS\Doubao\gh\autogh.ps1`，命令有 `shot / focus / nav / clickat / paste / pasteval / pasteonly / commit / invoke / find / buttons`。屏幕物理分辨率 2560×1440，`shot` 出的是 1280×720，**物理坐标 = 截图坐标 × 2**。

---

## 8. Release 正文怎么改

`release/RELEASE_NOTES.md` 只是本地草稿，**仓库里没有这个文件**（直接提交会 404）。线上正文只能走网页：

1. 打开 `https://github.com/damonuse/XiyuChat/releases/edit/v1.0.0`
2. 点 description 区域（位置每次不一样，先截图定位）
3. `Ctrl+A` 全选 → 粘贴新正文
4. UIA invoke 名字为 `Update release` 的按钮

正文口径：当全新发布写，不提旧版本号、不提"过渡期""以前的 1.2/1.3"这类今昔对比；不要出现"自动上传到 Release"这种机器腔，用正常人写说明的口气。

---

## 9. 网络 / 代理

这台机器访问 GitHub 很不稳定，实际观察到的情况：

- 系统代理由 Clash Party 提供，监听 `127.0.0.1:7890`
- **系统代理关掉（`ProxyEnable=0`）时，直连 `github.com` 有时能通、有时 connection reset**；`api.github.com` 反而更稳
- 代理开着但节点失效时，表现是全部超时（`ERR_CONNECTION_CLOSED` / TLS 握手失败）

机场：一元机场。订阅地址会变，变了就得重新导入：

1. 浏览器打开 `https://113.29.230.78:54888/#/dashboard`（**必须 https**，http 会被顶回 400）
2. 登录邮箱 `15221630397@163.com`
3. 引导页往下翻 → 捷径 → **一键订阅** → 弹出菜单第一项"复制订阅地址"
4. Clash Party（`D:\Program Files\Clash Party\Clash Party.exe`）→ 左侧当前配置那一行进入"订阅管理"
5. 先删掉旧的同名"一元机场"（卡片右上角 ⋮ → 删除 → 确认），再在顶部输入框粘贴新地址 → 点"导入" → 弹窗里导入方式选**直连下载** → 确定
6. 导入成功后在左侧"系统代理"打开开关，代理组里选节点（一般用美国电信）
7. **虚拟网卡（TUN）不要开**，会导致失联

2026-11-29 拿到的那条订阅地址（会过期）：

```
https://47.243.206.225/proxy?url=https://subscription.5188444.xyz/yiyuan?token=3f3542fb1b4a4f774b45f091554f3ea7
```

> 注意：`subscription.5188444.xyz` 这个域直连不通，但前面那层 `47.243.206.225/proxy` 中转可以直连拉到 200。Clash Party 里"直连下载"有时会报 `Client network socket disconnected before secure TLS connection was established`，换个时间重试或者先把系统代理打开再导入。

---

## 10. 已知坑 / 别踩

1. **别用 `curl -o $null`**，PowerShell 里 `$null` 会展开成空串，等于没重定向，整个页面会打到终端里。用 `NUL`。
2. **PowerShell here-string 里传 JSON 给 `python -c` 会丢内容**，改成先 `Write` 一个临时 .py 再执行。
3. 网页 `new/main/<末段不带斜杠>` 会建出嵌套目录，必须 `/new/main/<目录>/` + 文件名单独框。
4. Release 删除确认框鼠标点击不生效，得 `SendKeys "{TAB}"` + `{ENTER}`。
5. `Tag menu` 不支持 UIA InvokePattern，必须物理点。
6. `raw.githubusercontent.com` / `objects.githubusercontent.com` 下载经常超时（curl 28/56）。
7. 屏幕上经常有个白色窗口显示"无法安全地连接到此页面"——那是 **IDM 试用到期提醒**，不是浏览器报错，别去改浏览器设置。
8. 不要在没确认的情况下关 Chrome 的实验性开关（QUIC 那次改了等于没改，还惹人烦）。
9. iOS 真机验证时**用覆盖安装，别卸载重装**，否则沙盒数据会一起被清掉——看起来就像"数据又丢了"。

---

## 11. 三端协议弹窗

用户协议只在首次启动、或者协议版本号变化时弹一次。三端各自存版本号：

- 桌面端 `xiyu_ui/terms.py`：`TERMS_VERSION` + `paths.ROOT_DIR/terms.json`
- Android `MainActivity.java`：`TERMS_VERSION` 常量
- iOS `ChatView.swift`：`termsVersion = "1"` + `@AppStorage("terms_version")`

改协议内容时把版本号一起改掉，否则老用户看不到新条款。

---

## 12. 账号 / 证书

- GitHub：`damonuse`
- 一元机场：`15221630397@163.com`
- iOS 签名（只有截图，没有 .p12 和 .mobileprovision）：
  - Apple Distribution: Lisa Lint
  - TeamIdentifier `CXJMT25X8N`
  - 描述文件 UUID `B8666918-BA5B-4B99-A5C3-E3B38A7C9438`
  - 设备 UDID `00008132-001131EC1A45001C79`
  - 到期 2027-10-29
  - 没有这两个文件就只能继续出未签名 ipa

---

## 13. 本轮改动记录（2026-11-29）

一次提交包含：

1. **群聊共用一个世界**（三端）：群聊 prompt 只吃 `session.world`，角色个人 world 不参与，冲突以世界为准；新建群聊可以填，也可以从 JSON 导入。
2. **三端群聊 JSON 导入**：桌面端群聊窗口、Android 新建群聊、iOS 新建群聊都加了"粘贴 + 选文件"。
3. **iOS 数据落盘改造**：`UserDefaults` → 沙盒文件 + 原子写 + 延迟合并 + 后台兜底，修"聊一会儿记录回退"。
4. README 补了群聊世界、群聊 JSON 示例、三端导入入口。

提交信息：`群聊共用一个世界，三端支持导入群聊 JSON；iOS 数据改为沙盒文件存储，修掉聊天记录回退`

---

## 14. 还没做的

- 群聊已有会话的 `world` 为空时，没有"编辑世界背景"入口（目前只有新建时能填/导入）
- iOS 依旧只能出未签名 ipa（缺 .p12 + .mobileprovision）
- Android / iOS 的改动只做了本地结构检查，没跑过 CI 编译

---

## 15. 桌面端：托盘 / 开机自启 / 自动更新 / 安装位置记忆（2026-11-29 第二轮）

用户不需要 VPN，所以"检查更新"必须走国内能直连的 GitHub 加速镜像。

### 新增文件

- `xiyu_core/updater.py`（约 300 行，纯标准库）
  - `MIRRORS = ["https://gh-proxy.com/", "https://ghfast.top/", "https://ghproxy.net/", "https://gh-proxy.net/", ""]`，`fetch_via_mirrors(path)` 依次试，空字符串表示直连兜底。
  - `latest_release()` → `https://api.github.com/repos/damonuse/XiyuChat/releases/latest`，返回 version/tag/name/body/assets（实测 0.7 秒返回 1.0.0 + 15 个资产）。
  - `parse_version` / `is_newer` / `is_major`；`should_update(info, current, policy)`，policy 取 `off | major | all`，`major` 档额外放行 body 里含 `[重要]` 或「严重」的发布。
  - `pick_asset(info, kind)`：按 `platform.machine()` + `sys.maxsize` 判架构，绿色包取 `Xiyu-<ver>-windows-<abi>.zip`，安装包取名字含 setup 的 exe。
  - `download(asset, progress)`：Content-Length 比对（<98% 判不完整换线路重试），写 `.part` 再 `os.replace`。
  - `apply_update(zip_path, target, launch, pid, launch_args)`：生成 `%TEMP%\XiyuUpdate\apply_update.cmd`，
    `tasklist /FI "PID eq <pid>" /NH | find /I "<exe名>"` 轮询等进程退出 → `tar -xf`（系统自带 bsdtar，比 Expand-Archive 快）→ `xcopy /E /Y /Q` 覆盖 → 清临时 → `start "" "<exe>" <args>` → 自删；用 `DETACHED_PROCESS (0x8)` 拉起。
    **注意**：早先用 `find "<pid>"` 匹配行文本会被"内存占用数字"误命中，改成按 exe 名匹配。
  - 开机自启：`HKCU\Software\Microsoft\Windows\CurrentVersion\Run`，值名 `XiyuChat`，值 `"<exe>" --tray`；`autostart_enabled()` / `set_autostart()`。
  - 安装位置记忆：`HKCU\Software\XiyuChat` 的 `InstallPath` / `DataDir`；`remember_paths()` / `remembered()`。
- `xiyu_ui/tray.py`（纯 ctypes 托盘，不引 pystray）
  - 独立线程跑 Win32 消息循环：`RegisterClassExW` + `CreateWindowExW(HWND_MESSAGE=-3)` + `Shell_NotifyIconW` + `GetMessageW`。
  - 图标优先 `assets/icon.ico`，没有就用 `ExtractIconExW(sys.executable)` 取 exe 里嵌的图标，再不行 `IDI_APPLICATION`。
  - 左键单击 → 主界面；右键 → `TrackPopupMenu`（TPM_RETURNCMD）三项：打开主界面 / 快捷聊天 / 退出。
  - 线程里拿到的点击只 `ui_q.put(...)`，由 `App._poll` 在 Tk 线程执行，杜绝跨线程操作 Tk。
  - **坑**：`WNDPROC` 必须用 `c_ssize_t` 声明 lParam/wParam 并给 `DefWindowProcW` 设 argtypes，否则 64 位下回调抛 `OverflowError: int too long to convert`（每次消息刷一屏 traceback）。

### 改动

- `xiyu_core/storage.py`：`DEFAULT_CONFIG` 加 `close_to_tray / auto_update / update_policy / silent_update / autostart`（`load_config` 会按默认表补齐，旧配置自动兼容）。
- `main.py`：解析 `--tray`（开机自启，直接进托盘）、`--update`（更新后拉起，顺带清 `%TEMP%\XiyuUpdate` 里的旧 zip）。
- `xiyu_ui/app.py`
  - `main(start_hidden=)` 控制是否一开始就 `deiconify`。
  - `_build` 里标题栏下加一条默认隐藏的更新提示条（`self.upd_bar`，点文字触发 `_update_now()`，点 × 关闭）。
  - `_start_tray()` / 三种托盘动作 → `_show_window(quick=True)` 复用 `_set_input` + `_send()`；`_quick_chat()` 是置顶小窗（单行 Entry + 回车发送）。
  - `_on_close`：`close_to_tray` 且有托盘时改为 `withdraw()` + 气泡提示；`_quit_app()` 置 `_really_close` 后真退。
  - `_auto_check_update()`：启动 2.5 秒后查版本，`silent = START_HIDDEN and silent_update`；发现新版弹提示条，静默模式直接下载。
  - 下载在后台线程，进度经 `ui_q("progress")` 回报；`_apply_downloaded` 调 `apply_update`，静默场景重启用 `--tray`。
  - 安装目录不可写（如装到 Program Files）不硬替换，提示"打开发布页手动覆盖安装"（数据在数据目录，不受影响）。
- `xiyu_ui/dialogs.py`：`SettingsWindow` 新增第 5 个页签「更新与启动」——当前版本 + 「检查更新」按钮、自动检查开关、更新策略三档单选、静默更新、开机自启、关闭到托盘、打开安装目录；`_save()` 把这几项写进 cfg 并调 `updater.set_autostart()`。
- `installer/installer.py`
  - 读 `HKCU\Software\XiyuChat`（`InstallPath`/`DataDir`）+ `location.json` 兜底 + 扫 `%LOCALAPPDATA%\Programs\XiyuChat`，作为安装向导默认值；安装完写回注册表。
  - 覆盖安装前 `taskkill /f /im Xiyu.exe` 并等 1.2 秒，避免 `_internal` 里的 dll 被占用。
  - 新增 `--update` 参数：跳过欢迎页，只走「安装位置 → 选项」两页（数据目录沿用记住的值）。
- `README.md`：功能列表补托盘、自动更新、安装位置记忆三条。

### 自测记录

- `py_compile` 全部通过（main / updater / storage / app / tray / dialogs / installer）。
- `latest_release()` 实测走镜像 0.7s 返回 `1.0.0`、15 个资产。
- `Tray.start()` → ready=True、气泡与 tip 更新正常、`stop()` 正常退出（修完 lParam 声明后无 traceback）。
- `python main.py --tray` 静默启动 8 秒无异常输出。

### 待确认

- 「静默更新」目前定义为：**开机自启（`--tray`）启动时**若开关打开且策略允许，则后台下载 + 自动替换 + 以 `--tray` 重启；非自启启动只出提示条。用户尚未回话。

---

## 16. 群聊里角色之间互相可见（2026-11-29 第三轮）

问题：同一轮里，前面角色说的话在后面角色眼里是 `assistant` 消息，模型会把它当成"我说的"，于是不知道自己同场还有人，接话牛头不对马嘴。

改法（三端一致）：**"我"的台词才是 assistant，别人的台词一律走 user 侧并带「名字：」前缀。**

- 桌面端 `engine.build_messages`：
  - `user` 消息 → `role=user`，群聊前缀「用户：」；
  - `character` 消息：`speaker_id` 等于自己的 id → `role=assistant`（纯正文）；否则 → `role=user`，内容 `"名字：正文"`，并记下 `last_other`；
  - 没有 `speaker_id` 的旧记录退化成按 `speaker_name` 和自己名字比对。
  - 末尾提示改成「刚才最后说话的是「X」，现在轮到你（Y）回应…」。
  - `build_system` 的【同场角色】多一段：所有人同处一个世界、彼此看得见听得见，`「名字：」`开头的是别人的话不是你的，要接着刚才的话回应，不能把别人的经历当成自己的。
- Android `MainActivity.buildMessages`：同样逻辑（消息里只有 `speaker` 名字，按名字比对，和自己同名 → assistant，否则 → user + 前缀）。`buildSystem` 追加同一段话。
- iOS `ChatView.buildMessages`：同上，`m.speaker != c.name` 时走 user 侧。

验证（桌面端离线跑 `build_messages`）：甲/乙二人群聊，历史 = 用户「今晚住哪儿？」→ 甲「睡柴房就行」→ 乙「我出钱，开两间」。
- 甲的上下文：`user: 用户：今晚住哪儿？` / `assistant: 睡柴房就行。` / `user: 乙：我出钱，开两间。` / `user: 【刚才最后说话的是「乙」，现在轮到你（甲）…】`
- 乙的上下文：`user: 用户：…` / `user: 甲：睡柴房就行。` / `assistant: 我出钱，开两间。` / `user: 【…「甲」…轮到你（乙）…】`

也就是说两个人都能在自己的上下文里看到对方原话，并知道那句不是自己说的。

---

## 17. 桌面端：一次导入多个角色 / 直接载入 JSON 成群聊（2026-11-29 第四轮）

用户实机反馈两条：①「Windows 端没法多次载入角色」；②「不是应该能直接载入 JSON 变成一个群聊吗？怎么没做进去？」。查因：功能其实在（33997a5 起三端都有群聊 JSON 导入），但桌面端的入口是"创建角色 → 粘贴 JSON"，而 parse_character_json 只取第一个角色；主界面「＋ 新建群聊」在角色不足 2 个时直接弹提示拦住，用户拿一个 world+characters 的 JSON 无处可去。

改法（只动桌面端，Android/iOS 原本就在新建群聊页有完整导入）：

- xiyu_ui/dialogs.py
  - CharacterDialog 新增 ulk / group_world 两个属性；新增 _accept_bulk(raw)：用 parse_characters_json 解析，**≥2 个角色时不填表，整批交给主窗口**，顺手 parse_group_world 取公共世界，然后关掉对话框。
  - _paste_json 与 _import_json_file 都先走 _accept_bulk，单个角色仍旧回填表单（原行为不变）。
  - 创建角色页加一行说明："贴一个 characters 数组（可带 world）就能一次导入全部角色，两个以上会自动建成群聊"。
  - 群聊对话框 _add_group_members：JSON 带 world 时，若房间名为空则自动填 world 第一行（截 18 字），场景框同样自动填。该入口本来就可反复点，多次导入会不断追加成员并选中。
- xiyu_ui/app.py
  - _create_character 里检查 dlg.bulk，有就交给新方法 _bulk_import(items, world)。
  - _bulk_import：逐个 storage.new_character 落盘 → save_characters；**≥2 个就调 _do_create_group**（房间名 = world 首行，没 world 则"群聊 · 首角色 等 N 人"，members 是全部新角色，scene=world），直接 open_session 打开；只有 1 个时按普通单聊建会话。
  - 删掉 _create_group 里"角色不足 2 个就 return"的拦截——群聊对话框自己会提示"至少选两个角色"，而且里面就能导入成员，不该先拦在门外。

验证：批量 JSON {"world":"架空学院…","characters":[甲,乙]} → parse_characters_json 返回 2、parse_group_world 返回 world；两个文件 py_compile 通过。GUI 全流程需在打包后的实机确认（开发机不便抢用户正在用的窗口）。

已知未处理：parse_character_json（单角色路径）语义未变，单角色 JSON 仍需点"保存"。

---

## 18. 版本号 1.0.0 → 1.1.0（2026-11-29）

原因：`updater.should_update` 用 `parse_version` 比版本号，`is_newer` 只认严格更大。只要一直挂在 1.0.0，已安装用户点"检查更新"永远得到"已是最新"，自动更新等于失效；用户 19:28 装的就是 1.0.0，这轮改完他也收不到。

处理：把桌面 `xiyu_core/paths.py`、`installer/installer.py`、CI `env.VERSION`、Android `versionName/versionCode(100→110)`、iOS `MARKETING_VERSION/CFBundleShortVersionString`、README 下载表全部改成 1.1.0。CI 的 `softprops/action-gh-release` 用 `tag_name: v${VERSION}`，dispatch 时会自己建 `v1.1.0` 这个 Release 并上传 15 个资产，不用手工建；正文照样可以用网页编辑器补。

注意：旧的 `v1.0.0` Release 保留，作为历史版本；`latest_release()` 取 `/releases/latest`，会自动指向 v1.1.0。以后每次发版都要递增，否则自动更新不触发——这是硬性规矩。


补充（同一轮）：`CharacterDialog._accept_bulk` 只置 `bulk` / `group_world`，**不自己 destroy**；由调用方先 `win.destroy()` 再 `self.destroy()`，否则父窗先没了、再 destroy 子窗会抛 TclError。离线用 withdrawn 的 Tk root 跑过：双角色 JSON → `bulk=2`、`group_world` 正确；单角色 JSON → 返回 False 走原表单路径。

发布结果：CI run `46260204931`（head `ea44eb9`）9/9 success，v1.1.0 的 15 个资产在 2026-11-29 12:03 全部重出；Release id `462313940`，正文 3549 字符（含"一个 JSON 直接开群聊"一节）。


---

## 19. 自动更新真的没下下来——两个硬坑（2026-11-29 第五轮）

用户反馈「只发现没有下载」，要求"直接替换 1.1.0"。

**现象归因**

1. `_on_update_result` 只有 `silent`（开机自启进托盘）那条路径会 `_update_now(quiet=True)`，其余情况只出黄条等人点。用户看到"发现新版本"就以为会自己下。
2. 就算点了，`updater.apply_update` 也跑不通。实测：生成的是 `.cmd`，里面用 `timeout /t 1` 等旧进程退出。**窗口程序没有控制台**，`timeout` 直接 `ERROR: Input redirection is not supported`，返回码非 0 但脚本不看，接着 `tar`/`xcopy` 就往被占用目录拷，`xcopy` 报 `Access is denied` / `File not found`，最后 `del zip` 无条件执行——包被删了，目录还是旧的。日志为零，用户只看到"没动静"。
3. 顺带发现：`subprocess.Popen(..., creationflags=0x00000008 /*DETACHED_PROCESS*/)` 拉 `powershell.exe`，进程秒退、脚本一行不执行（cmd 用同样标志是正常的）。必须用 `0x08000000 /*CREATE_NO_WINDOW*/`。

**改法**

- `xiyu_core/updater.py::apply_update` 整个重写：生成 `%TEMP%\XiyuUpdate\apply_update.ps1`，用 `while (Get-Process -Id <pid>)` 轮询等旧进程退出；`Expand-Archive` 解压；`Copy-Item -Recurse -Force` 覆盖；**拷贝完且 `Xiyu.exe` 在位才删 zip 和临时目录**；失败只删 zip 不删目标；全程 `Add-Content` 写 `apply_update.log`（带时间戳）。启动命令按 `launch_args` 有无分别用 `Start-Process -FilePath` / 加 `-ArgumentList`。后台用 `CREATE_NO_WINDOW` 拉起。
- `xiyu_ui/app.py::_on_update_result`：`auto_update` 开着且策略不是 off 时，发现新版**直接 `_update_now(quiet=True)`**，黄条实时显示百分比，下完自动退出替换重启。
- 版本升到 **1.1.1**（1.1.0 的包已经发出去了，改 updater 只能再发一版）。

**实测（临时目录，pid=999999 模拟进程已退）**：`extract … copying files … copy done`，`Xiyu.exe` 就位、zip 自动删掉、`old.txt` 还在、目标目录文件齐全，全程约 12 秒。下载链路另测：`latest_release` 1.3s，12.3MB 包约 2 分钟（镜像速度一般，但能完成）。

**给用户的补救**：他现在装的是 1.0.0（19:28 那版），自动更新一旦可用会直接发现 1.1.x；若旧版 updater 仍不灵，重下 `XiyuSetup.exe` 覆盖安装即可，数据不受影响。


补充（1.1.2）：自动下载那条分支加了 `sys.platform == "win32"` 判断，`_update_now` 在非 Windows 上也直接 `open_release_page()`，避免 Linux / macOS 用户被自动拉去下 Windows 的 12MB zip 再失败。1.1.2 只为修这一条，桌面端其余行为不变。


---

## 20. WinError 32：多实例抢同一个文件 + 替换永远失败（2026-11-30）

用户报「更新下载失败，WinError 32 另一个程序正在使用此文件」。

现场：`%TEMP%\XiyuUpdate\apply_update.log` 里同一份日志出现三轮更新（07:05:23 / 07:06:19 / 07:06:41），每轮 `copy done, errors=21`，而 `D:\...\XiyuChat\Xiyu.exe` 的 `LastWriteTime` 还停在 1.1.1 的构建时间（12:23:04），部分 `_internal` 文件已是 1.1.2（13:21）。也就是：**exe 从来没被替换成功，版本号一直是 1.1.1，所以每次启动都又检测到 1.1.2，再更新、再失败**。多个实例还会同时往 `XiyuUpdate\Xiyu-1.1.2-windows-x64.zip` / `.part` 写，于是报 WinError 32。

**根因两条**

1. `updater.download` 目标文件名固定（`asset["name"]`），`.part` 也固定。多开窗口时两个进程同时写同一个 `.part`，`open(..., "wb")` 直接 `PermissionError [WinError 32]`。
2. `apply_update` 生成的 PS 脚本只 `while (Get-Process -Id <自己的 pid>)`，**别的 Xiyu 实例还开着**，`Xiyu.exe` 被映射在那些进程里，`Copy-Item -Force` 覆盖不了；脚本用 `-ErrorAction SilentlyContinue` 把报错全吞了，只打印 `$Error.Count`，然后照样 `Start-Process` 拉起旧 exe——死循环。

**改法**

- `download`：先看 `dest` 是否已存在且大小 ≥ 声明大小的 98%，是就直接复用（还回调一次进度）；`.part` 改成 `dest + ".<pid>.part"`；遇到 `PermissionError` / `winerror==32` 换一个新名字重试。
- `apply_update` 脚本：
  - 先等自己的 pid（最多 20 秒，超时强杀），再 `while (Get-Process -Name 'Xiyu')` 等**所有**实例退出，最多 15 秒，之后 `Stop-Process -Force`。
  - 拷贝改成 4 次重试循环，`Copy-Item -ErrorAction Stop` + `$Error.Clear()`，每次打印具体错误。
  - 校验：比较 `src\Xiyu.exe` 与 `目标\Xiyu.exe` 的字节数，一致才算成功；成功才删 zip，失败保留 zip 供下次复用（此时不会重复下载）。
  - 日志记录每步，包括 attempt N、src/dst exe 大小、COPY FAILED / zip kept。

版本升到 1.1.3。


## 21. 1.1.4：WinError 32 的真凶是"单个 dll 被占用"

现场：1.1.3（ffd215c）的"等所有实例 + 4 次批量重试 + exe 大小校验"在真机上依然 `COPY FAILED`，日志里每轮只有一条错：

```
[07:20:50] copy attempt 2 had 1 error(s), first: 对路径"D:\...\_internal\api-ms-win-core-file-l1-2-0.dll"的访问被拒绝。
```

排查记录：

- 当时 `Get-Process Xiyu` 为 0，不是 Xiyu 自己占着；`Get-Process | Where Modules.FileName -like '*XiyuChat*'` 也查不到任何进程映射了安装目录里的文件。
- 该 dll 属性只有 Archive，`icacls` 正常（Authenticated Users 有 M），但 `[IO.File]::Open(...,'Open','ReadWrite','None')` 报"being used by another process"，说明确实有别人持有句柄——大概率是 Defender 实时防护在扫描。
- 而 `Rename-Item` 是可以成功的。所以解法不是"等"，而是"挪开再写"。

改动（`xiyu_core/updater.py` 的 ps1 模板）：

- 批量 `Copy-Item -Recurse` 换成 `Get-ChildItem -Recurse -File` 逐个覆盖；单个文件失败就把旧的改名成 `<name>.old_<HHmmss>` 再写；成功之后清掉这些 `.old_*`。
- 判定成立的条件仍是"源/目标 `Xiyu.exe` 字节数一致且本轮无 error"，最多 3 轮。
- 新增防死循环：`apply_update` 发起前由 `_apply_downloaded` 调 `updater.note_apply(paths.VERSION)` 写 `%TEMP%\XiyuUpdate\last_apply.txt`（`版本|时间戳`）；启动时 `pending_apply_retry(paths.VERSION)` 若发现"同一个版本号 + 30 分钟内"，认为上次没换成，本次不自动更新，只在黄条提示"上次自动更新没换成，点这里重试一次"。换成功后版本号变了，标记自然失效并被删除。

实测（2026-11-30 07:2x，用 1.1.3 的包手工按同样逻辑覆盖）：

- 装到 `D:\Users\ASUS\AppData\Local\Programs\XiyuChat`，`errors=0`，`Xiyu.exe` 2242526 → 2243792，LastWriteTime 到 11-29 23:13:32，新进程 11732 正常起来，黄条消失。
- 结论：先前的失败只卡在那一个被占用的 dll；改名回退能彻底绕开它。

1.1.4 同时改了所有版本号位置（workflow VERSION、paths、installer、ios project.yml 两处、android versionName/versionCode 114、README 下载表、说明稿）。

## 22. 1.1.5：放弃原地覆盖，改成"铺一份新的 + 目录对调"

1.1.4 的逐文件覆盖在真机上又栽了，而且栽得更难看：

```
[07:34:25] still alive after 20s, forcing stop
[07:34:37] copying files
[07:35:39] copy error: \_internal\api-ms-win-core-file-l1-2-0.dll
```

关键观察：旧的那份改名能成，但**新的写不回去**，路径上留下 0 字节。说明进程虽然被 Stop-Process 杀了，`_internal` 里几个 `api-ms-win-*` 存根的句柄还没松，文件名被占着。

结论：只要还在"往旧目录里写"，就一定会和残留句柄、杀软扫描打架；这不是靠重试次数能解决的。

1.1.5 的流程（`updater.apply_update` 的 ps1 模板）：

1. 等进程（自己 20 秒 → 所有 Xiyu 15 秒 → 强杀）；
2. 解压到 `%TEMP%\XiyuUpdate\unpack_<ts>`；
3. 在安装目录同级铺一份 `.<安装目录名>.new`（新目录，没有旧文件、没有句柄冲突）；
4. 旧目录改名成 `.<安装目录名>.old_<HHmmss>`，新目录改名进原位（`[IO.Directory]::Move`，两次目录级操作）；
5. 比对 `Xiyu.exe` 字节数，一致才算成功，顺手删掉 `.old_*`；不一致就把两边再换回去（回滚），安装包留着；
6. 全程写 `apply_update.log`，失败保留 zip。

副产品：更新速率从"逐文件 1~2 分钟"变成"整目录拷贝 + 两次改名"，实际一两秒。

同时保留 1.1.4 加的冷却机制：`note_apply()` 写 `last_apply.txt`，同一版本号 + 30 分钟内不再自动重试，只在黄条提示手动重试。

## 23. 1.1.8 最终替换方案（Windows，实测通过）

- 结论：Python 解压、Python 预拷贝、PowerShell 只收尾。
  - Python 端 zipfile.extractall 解到安装目录同级的 .目录名.new；copy_tree_now() 在进程还活着时就把大小不同的文件覆盖掉（跳过 Xiyu.exe），失败的相对路径记进 pending.txt。
  - ps1 只做：等自己 pid（20s 强杀）→ 等所有 Xiyu 退出（15s 强杀）→ 按 pending 逐条 Copy-Item（3 轮）→ 比对 Xiyu.exe 字节数 → 一致才删包/删暂存/重启。
  - 实测日志：attempt 1: copied=1 errors=0 / update verified / copy verified / zip removed。
- 防死循环：note_apply() 写 %TEMP%\XiyuUpdate\last_apply.txt，同版本 30 分钟内不再自动重试，只把黄条改成「重试一次」。
- 已被证明走不通的路（勿重复）：整目录 Move 对调、robocopy 铺目录、无控制台进程里 Expand-Archive 解中文名 zip、批量 Copy-Item -Recurse。

## 24. 1.1.9 全平台自动更新

- updater.pick_asset 按 sys.platform 分流：Windows 挑 windows-<abi>.zip，Linux 挑 linux-<abi>.tar.gz，macOS 挑 macos-<abi>.dmg。
- Linux / macOS：apply_update_posix()。Linux 用 tarfile 解到 .目录名.new，Python 先换文件，sh 脚本等 pid 退出后补写本体、chmod +x、nohup 重启；macOS 不走解压，脚本用 hdiutil attach 挂 dmg 再 ditto 覆盖整个 Xiyu.app，最后 open -a。
- Android：新增 UpdateHelper.java，查 /releases/latest → 按 Build.SUPPORTED_ABIS 选 apk → 镜像下载到应用私有目录 → FileProvider + ACTION_VIEW 拉起系统安装器（需 REQUEST_INSTALL_PACKAGES，未授权时先跳「安装未知应用」设置页）。
- iOS：新增 UpdateChecker.swift，启动时查版本、弹窗提示并打开发布页。iOS 不能自己装自己（未签名 IPA 只能靠 AltStore / Sideloadly 覆盖安装），这是平台限制，不是没做。
- 设置页「更新与启动」：新增 notify_update（有新版本时提醒我），update_policy == off 时 _sync_update_state() 把自动检查 / 提醒 / 静默更新一起置灰禁用。
- 坑：批量改 yml/gradle 用 -replace + Set-Content -NoNewline；写 Swift 文件别用带转义的批量替换，直接整文件覆盖。

## 25. 1.1.11 中括号设定与撤回

- 中括号设定：engine.extract_bracketed() 认【】、〖〗、［］、[] 四种括号，trusted_facts_note() 拼一段"既定事实必须接受"的说明，追加到本轮 user 消息末尾（单聊、群聊都追加）。没括号就不追加，角色可以照常怀疑。Android 用 bracketFacts()、iOS 用 bracketFacts(_:)，规则文案三端一致。
- 撤回：桌面端输入框左侧「＋」按钮（RoundButton）弹出 tk.Menu，第一项 _undo_last()：从当前会话消息里找最后一条 role=user 的记录，连同其后的角色回复一起删掉、save_messages() 重存、chat_view.set_conversation() 重绘，原话塞回输入框；同一菜单还有 edit_undo 和清空。
- 注意：撤回只在非生成状态下允许（sid in self.rounds 时提示等回复完）。

## 26. 1.1.12 安全与稳定性第一批（2026-12-05）

起因是一份针对 99f4427（1.1.10，桌面端 5174 行）的审计。拆两批，这是第一批：更新通道、消息泵、日志。第二批（更新流程改回 stage→同卷 rename 双改名 + 反向回滚、macOS src_dir = app_root 死 bug、pgrep 误杀、托盘图标句柄泄漏）留到验过这批再动。

- 更新包哈希校验：GitHub Release API 确实返回每个 asset 的 `digest`（实测 releases/latest 有 `sha256:8f63…`）。latest_release() 把它剥前缀、小写化塞进 asset["digest"]；download() 每下完一个线路就 sha256_file() 核对，不匹配就删掉换线路，八条都不行就抛错。**Release 没给 digest 时直接拒绝下载安装**，提示去发布页手动下载——宁可不更新，也不装来源不明的 exe。
- 镜像不再当作信任来源：fetch_via_mirrors() 改成返回 `(payload, trusted)`，先给直连一个 5 秒短超时（拿到 trusted=True），失败才走 gh-proxy 等镜像（trusted=False）。latest_release() 把 trusted 一起带出。trusted=False 时 UI 只显示"来源未经校验，请到发布页手动下载"，绝不触发自动安装。短超时的原因：国内直连 GitHub 经常要等十几秒才失败，等太久像程序卡死。
- 默认不再静默自动装：新增配置 `auto_download`（DEFAULT_CONFIG 里默认 False）。_on_update_result() 只有 auto_download 为真且 trusted 为真才调 _update_now(quiet=True)；否则只更新提示条 + 托盘 notify。设置页「更新与启动」加了一个复选框，silent_update 的说明改成"仅在上面一项打开时生效"。
- 替换前二次校验：apply_update() / apply_update_posix() 新增 digest 参数，动手前再核一遍哈希（下载完到替换之间隔了几分钟，文件可能被改）。app._apply_downloaded() 从 self.update_asset 取 digest 传下去。
- copy_tree_now() 的"大小相等即最新"改成 _same_file()：先比 size 快速跳过，再比 sha256。以前改一个数字、大小不变就会静默漏装，最后只校验 Xiyu.exe 字节数，日志写 update verified 而实际是新旧混合代码。
- zip 解压加路径穿越检查（extract_to_stage），tarfile.extractall 显式传 filter="data"（3.9/3.10/3.11 上不是默认值，恶意 tar 能写到 ~/.bashrc）。注意 3.9 不支持 filter 关键字，所以包了 TypeError 回退。
- 消息泵兜底：app._poll() 整体 try/finally，finally 里排下一次 after。以前 _handle/render 抛一次异常，`self.root.after(60, self._poll)` 就执行不到，泵永久停摆——窗口还活着、还能打字，但发出去没任何反应，是最难查的假死。现在异常写 updater.log 并显示在提示行（只显示前 3 次）。
- bbox 判空：chat_view 新增 _bbox()，canvas.bbox 在文本为空/未渲染时返回 None，以前直接 bbox[3] 就 TypeError。现在兜底成小尺寸，排版继续。
- 跨线程 after：widgets.ui_call()（installer.py 里有一份本地副本，它是独立单文件），替换 app.py:824、dialogs.py 113/457/553、installer.py 两处。Tk 的 after 底层是 tk.call，主线程不在 mainloop 时会抛 RuntimeError: main thread is not in main loop，子线程没人接就断流程。
- 托盘"快捷聊天"修好：_quick_send() 原来调 self._set_input(text)，这个方法根本不存在，AttributeError 被 try/except 吞掉后输入框仍是空的，_send() 直接 return——这个功能其实一条消息都没发出去过。现在直接写 txt_input。
- 日志落地：paths.LOG_FILE 早有定义但没人写。updater.log() 懒导入 paths 后追加写 `[时间] updater: ...`，全程 try/except；app.main() 装 sys.excepthook 把未捕获异常也写进去，并记一条启动日志（版本、平台、frozen）。
- 提示词两条新规则（1.1.12 主功能）：engine.HARD_FACT_RULE（设定即事实，最高优先级）与 engine.BRACKET_RULE（括号里不是台词，只有带冒号+引号如【她：“你好”】才算谁说出口的话），trusted_facts_note() 补一句"这些是设定不是台词"。Android MainActivity.HARD_FACT_RULE/BRACKET_RULE、iOS ChatView.swift hardFactRule/bracketRule 三端文案一致。
- 实测记录（2026-12-05）：latest_release → v1.1.11 / assets=15 / trusted=True / digest c566963da2fc…；同尺寸全零假包被识破并重下；改坏一字节的缓存包被删重下；二次调用直接复用。
- 发布说明接上 CI：build.yml 的 windows-x64 job 里加了 body_path: release/RELEASE_NOTES.md（只在这一个 job 写，避免多 job 互相覆盖）。约定 **release/RELEASE_NOTES.md 只放当前这一版**，历史版本挪到 release/NOTES_ARCHIVE.md，否则 Release 页面会堆一堆旧版本细节。此前所有版本 Release 正文都是空的，因为工作流从没传过 body。

## 27. 1.1.13 第二批：macOS 真更新、回调入队、密钥加固（2026-12-06）

用户逐条复核了 1.1.12，指出七处"以为修了其实没有"。这一版处理了其中六条，剩下更新源签名（自动更新的信任根）和 APK 只发 universal 两项需要他决定。

- **自己挖的坑先填**：1.1.12 给 updater 加了个模块级 `log()`，而 `apply_update_posix()` 里本来就有一个局部变量 `log = apply_update.log`，同名 → 函数内 `log(...)` 直接 UnboundLocalError。已把局部变量改名为 `log_path`。教训：给模块加通用名函数前先 grep 同名局部变量。
- **macOS 自动更新原来完全是假的**：`src_dir = app_root`（旧的 .app 自己）、dmg 从未挂载、`expected` 取自旧 app → 恒等 → 每次都写 `update verified`，版本号不变。1.1.12 加了 digest 校验后更隐蔽（dmg 哈希是对的，只是内容根本没被用上）。现在：`hdiutil attach -nobrowse -readonly -mountpoint` → 找 `*.app` → `plistlib` 读 CFBundleShortVersionString 和期望版本比对 → `ditto` 到同卷 `.<App>.new` → detach。脚本退出后只做两次目录改名（旧→.old-ts，新→正式名），失败回滚。验证脚本内容用 monkeypatch 跑过：DST 是 .app 根、不是 Contents/MacOS。
- **跨线程回调改真队列**：`widgets.ui_call()` 现在只往 `queue.Queue` 里塞函数，主线程的 `ui_pump_start(root)` 起一个 40ms 定时泵取出执行，单个回调抛异常不影响后续。installer.py 是独立单文件，内置一份同样的泵，在 `Wizard.__init__` 里启动。之前那版是"重试 3×50ms 的 after"，失败就静默丢弃。
- **失败计数**：`last_apply.txt` 格式改成 `版本|时间戳|失败次数`。`pending_apply_retry()` 返回连续失败次数（0=无记录）；同版本连续 3 次没换成就停止自动重试，提示条改成"手动下载"，点击直接开发布页（`_update_now()` 在没拿到版本信息时打开 RELEASES_PAGE）。
- **writable() 测父目录**：更新要在安装目录同级建 `.目录名.new`，父目录只读时原来要下完 12MB 才炸。
- **tar 解压自己校验** `_safe_extract_tar()`：绝对路径、`..`、设备/管道、指向解压目录外的软/硬链接全部拒绝，然后才 `extractall(filter="data")`（3.12+ 叠一层，3.9-3.11 靠前面的手工检查，不再是裸 extractall）。
- **pgrep 精确化**：脚本里 `pgrep -f "$DST"` → `pgrep -x "$EXE"`，不再误杀命令行里含安装路径的进程。
- **secure.py**：DPAPI 传固定附加熵 `_DPAPI_ENTROPY`；老密文（无熵）能解开则自动迁移重存（`_needs_rewrite`），迁移失败不影响读取；`_write_private()` 用 `os.open(..., 0o600)` 建临时文件再 replace，消掉 0644 窗口期；`load_api_key()` 解不开时把文件改名成 `.unreadable-<ts>` 并**抛异常**，`storage.load_api_key()` 包成 RuntimeError，`App._read_key()` 捕获后存 `_key_error`，首次运行检查弹窗说明——不再静默返回 "" 把用户的旧 Key 覆盖掉。
- 实测：DPAPI 新格式往返、坏文件改名、老格式迁移后重读、tar 三种路径判定、失败计数 1→2→3、回调泵（含一个会抛异常的回调）全部通过；`main.py --tray` 冒烟 8 秒无 stderr，日志只有启动行和更新检查行。
- **未做（等用户定）**：① Release 元数据签名（minisign/Ed25519，公钥内嵌、私钥进 CI secret），否则 `trusted` 门槛在国内网络下等于关掉自动更新；② Android 5 个 ABI 包内容完全相同（sha256 一致），建议只发 universal。
