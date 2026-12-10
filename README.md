# MagPlayer 2.5.3

磁力链接 / 种子文件的**下载 + 边下边播 + 字幕**工具，双端独立运行，不依赖浏览器：

- **Windows 桌面版**：Python + PySide6 界面，libtorrent 下载，mpv 播放。
- **安卓版**：Java + Media3(ExoPlayer) 播放，jlibtorrent 下载，无需电脑。

两端共用同一套播放记录格式，可以通过**坚果云 WebDAV**在多台设备间同步观看进度、收藏和站点。

## 安全与隐私

- WebDAV 密码不写进 `config.json`：macOS 存系统钥匙串，Windows 用 DPAPI 加密，Linux 用 `secret-tool`；
  取不到系统凭据时才退回权限 `0600` 的 `secrets.json`，同步成功后会清掉旧的明文 `pass` 字段。
- 收藏、播放记录、任务、站点、配置都走「临时文件 + fsync + 原子替换」，并保留 `.bak`；
  主文件损坏时自动从备份恢复，避免崩溃/断电把整库清空。
- 在线字幕翻译默认关闭；第一次点「翻译成中文」会弹窗说明文本将发送到 MyMemory，可在
  「设置 → 播放 → 允许在线字幕翻译」里永久开启。
- 内置的影视/字幕站点只是索引入口，内容由第三方站点提供；设置页有合规提示，站点可自行删除/替换。
- BT 默认「公网」模式会做 UPnP/NAT-PMP 端口映射并加入 DHT；不想被连接/做种可在
  「设置 → 网络」切到「仅本机/局域网」或「离线」。
- 崩溃日志写到数据目录的 `crash.log`，不含密码；反馈问题时可以附上。

## 下载安装

**[Gitee Release（推荐）](https://gitee.com/xyqjq/mag-player/releases)** ｜ **[GitHub 备份（镜像）](https://github.com/xyqjq/mag-player/releases)**

> 两个地址的源码和附件一致；Gitee 万一被下架，可以从 GitHub 这边下载。

- `mag-player-<版本>.apk`：安卓安装包，直接装；装过旧版会覆盖升级，数据保留。
- `mag-player-<版本>-src.zip`：完整源码。PC 端没有预编译 exe，按下面「Windows 桌面版」两步跑起来即可。
- 安卓版自带更新检查：设置页「检查更新」，启动时也会每天静默查一次。更新源是仓库根的
  [`latest.json`](latest.json)：**先试 Gitee，连不上自动换 GitHub**；清单里的 `apk_backup`
  是备用下载地址，主地址下载失败会再试一次备用地址。

## 功能

- 粘贴磁力链接 / 选择 `.torrent` 文件即可建任务；剪贴板里有磁力链接时桌面版会提示一键添加。
- **边下边播**：只优先下载正在看的那一段，进度条拖到哪就补哪段数据。
- 多文件种子默认**只下载当前播放的这一集**（省流量），文件页可以点「恢复整包下载」把其它文件也加入下载。
- 播放器：暂停/快进快退、倍速、音量、全屏、独立窗口；音效预设（人声增强 / 低音增强 / 宽声场）。
- 字幕：自动匹配同目录字幕，支持 SRT/VTT/ASS/SSA 文本字幕和 PGS(`.sup`)/VobSub(`.idx+.sub`) 图形字幕；字号、颜色、描边、位置可调；云翻译默认关闭，开启前会明确提示文本会发往第三方。
- 电影库：按任务和下载目录聚合视频，自动抽帧生成海报，可收藏、改片名、换海报、只下这一部。
- 播放记录：自动记录看到第几秒，换设备可以接着看；记录里带磁力链接，任务没了也能重建。
- 站点收藏：一键把片名套进站点搜索模板，直接打开网页搜片/搜字幕。
- **多设备同步**：坚果云 WebDAV，同步观看记录、收藏、站点，冲突按更新时间取新。

## Windows 桌面版

### 运行

需要 **Python 3.10+**（本机验证过 3.12）。

1. 安装 mpv：把 mpv 放进 `desktop\mpv\mpv.exe`，或者装到系统 `PATH`，或者放在 `C:\Program Files\mpv\mpv.exe`（程序会按这三个位置自动找；找不到会弹提示，但下载功能不受影响）。
2. 创建虚拟环境并装依赖：

   ```powershell
   cd desktop
   py -3.12 -m venv ..\.venv
   ..\.venv\Scripts\python.exe -m pip install -r ..\requirements.txt
   ```

3. 启动：

   ```powershell
   ..\.venv\Scripts\python.exe main.py
   ```

   也可以直接双击根目录的 `启动.bat`（首次会自动建虚拟环境、装依赖，然后启动桌面版）。

自检入口（可选）：

```powershell
python main.py --selftest   # 只验证窗口能创建，打印 SELFTEST window-ok
python main.py --shot       # 截图到 data/shot.png
python main.py --playtest   # 用测试视频源验证 mpv 播放链路，写 data/playtest.log
```

### 打包成 exe

```powershell
cd desktop
..\.venv\Scripts\python.exe -m PyInstaller ..\MagPlayer.spec
```

产物在 `dist\MagPlayer\`，把 `mpv\mpv.exe` 一起放进产物目录即可。

## macOS 桌面版

Windows 桌面版的代码在 macOS 上直接复用，只有「mpv 画面怎么嵌」这一层不同：macOS 的
mpv 不支持 `--wid` 嵌入（实测给了 hwnd 也会另开窗口），所以 macOS 版改用 **libmpv 的
render API**，把画面直接画进 Qt 的 `QOpenGLWindow`（用 `createWindowContainer` 嵌入）——单窗口、无独立 mpv 窗口，
进度/暂停/seek/倍速/音量/字幕/音轨/全屏都走同一个 libmpv 句柄，
播放记录/电影库/同步与 Windows 完全一致。

### 运行

**DMG 用户**：直接打开 `dist/MagPlayer.dmg`，把 app 拖进「应用程序」即可；包内已带 libmpv /
FFmpeg / mpv，不要求目标机装 Homebrew（首次启动仍可能弹防火墙提示）。当前是 ad-hoc 签名，
Gatekeeper 若拦截，右键 → 打开。

**源码运行**：需要 macOS 14+（PySide6 6.12 的 wheel 最低要求 14.0）、Homebrew、Python 3.10–3.13
（本机验证 Apple Silicon M1 Pro + Python 3.12 + mpv 0.42）。

1. 双击根目录的 **`安装-Mac.command`**：检查 macOS/Python 版本，自动 `brew install mpv`
   （优先清华 bottle 镜像）、创建 `venv-mac`、装 `PySide6-Essentials` 和 `libtorrent`
   （清华 PyPI 源，首次约 2–5 分钟），最后跑一遍 `--doctor`。
2. 双击 **`启动-Mac.command`**。也可以在终端跑：

   ```bash
   venv-mac/bin/python desktop/main.py
   ```

目录名请用 `venv-mac`，**不要用 `.venv-mac` 这种点开头的目录**：Qt 的 `QDir` 默认过滤隐藏目录，
会把里面的平台插件当成不存在，启动时报 `Could not find the Qt platform plugin "cocoa"`。

自检入口（与 Windows 相同）：

```bash
venv-mac/bin/python desktop/main.py --doctor     # 环境体检：Python/Qt/libtorrent/mpv/libmpv/数据目录
venv-mac/bin/python desktop/main.py --selftest   # 窗口能创建：SELFTEST window-ok
venv-mac/bin/python desktop/main.py --shot       # 截图到 desktop/shot_main.png / shot_lib.png
venv-mac/bin/python desktop/main.py --playtest   # mpv 播放链路，结果写 desktop/playtest.log
venv-mac/bin/python desktop/test_mpv.py          # mpv IPC / 字幕属性
venv-mac/bin/python desktop/test_play.py         # 自动生成测试片并走完整播放器链路
```

macOS 打包版的用户数据（播放记录、电影库、站点、封面、字幕缓存）在
`~/Library/Application Support/MagPlayer/`（首次启动会自动迁移旧 `磁链影院/` 目录，同卷直接移动），升级/重装不会丢；如果 `.app` 同级存在
`data/` 目录，则优先用便携模式。Windows/Linux 仍保持 exe 同级 `data/`。

### 格式、字幕与 HDR

- 视频格式白名单统一在 `desktop/media_formats.py`：除常见 MP4/MKV/AVI/MOV/TS/WebM 外，还支持
  VOB、M2TS/MTS、OGV、ASF、F4V、DIVX、RM、WMV、WTV、DVR-MS、MXF 等 27 种扩展名；电影库扫描、
  文件对话框、种子文件识别、HTTP `Content-Type` 都走同一份名单。
- 字幕：SRT/VTT/ASS/SSA 等文本字幕，以及 PGS(`.sup`)、VobSub(`.idx` + `.sub`) 图形字幕。
  自动匹配会识别同名字幕；选中 VobSub 的 `.sub` 时会自动改用 `.idx`，图形字幕由 mpv 直接渲染，
  不再显示“0 条”。
- HDR：设置里「HDR 视频自动色调映射」默认开启，只对 PQ/HLG 片源生效（SDR 不受影响）；
  「10bit 输出」是实验项，显卡/显示器不支持时自动回退 8bit。
- 音频：「音频直通 DTS/TrueHD/AC3」和「音频独占」默认关闭，需要功放/接收机时再开。
- ISO/IMG：电影库「＋ 打开光盘镜像」会挂载镜像并列出 `BDMV/STREAM/*.m2ts`、`VIDEO_TS/*.VOB`，
  选一个标题播放，关闭播放器自动卸载。Linux 暂不自动挂载，请手动 mount 后拖视频进来。
- Windows 可运行根目录的 `桌面端自检.bat`：依次跑 `--doctor`、`test_formats.py`、`test_play.py`；
  `--doctor` 会检查 mpv 是否带 H.264/HEVC/AV1/VP9/MPEG-2/VC-1 和 AAC/AC3/EAC3/DTS/TrueHD/FLAC 解码器，
  防止 mpv-lite 缺解码器。
- 桌面版更新检查读仓库根 `latest.json` 的 `desktop_version` / `desktop` 字段；没有 `desktop_version`
  时不会提示，避免把安卓版本号误当成桌面版。`--doctor` 和「设置 → 检查更新」可手动查。
- `.github/workflows/desktop-smoke.yml` 会在 Windows/Linux/macOS 上跑 `test_formats.py`，
  覆盖扩展名、MIME、HTTP Range；GitHub 镜像/CI 可直接用，Gitee 仓库需要自建流水线或手动跑 `桌面端自检.bat`。

### 打包成 .app / DMG

```bash
./build_mac.sh
```

脚本用 PyInstaller 生成 `.app`，ad-hoc 签名后打成 `dist/MagPlayer.dmg`；**DMG 是唯一交付产物**，需要单独 `.app` 时从 DMG 里拖出来。
构建在 `$TMPDIR` 下完成：仓库放在 iCloud/Documents 时，fileprovider 会给 `.app` 和
Qt framework 反复写 `com.apple.FinderInfo`，导致 `codesign --verify` 报
`resource fork, Finder information, or similar detritus not allowed`；在 `/tmp` 构建并签名、
再 `ditto --noextattr` 把 DMG 拷回可避开；如果把 `.app` 文件夹直接放进 iCloud 目录，fileprovider 会重新加 xattr，所以不复制 `.app`。验证方式：

```bash
hdiutil attach -nobrowse -readonly dist/MagPlayer.dmg
codesign --verify --deep --strict "/Volumes/MagPlayer/MagPlayer.app"
"/Volumes/MagPlayer/MagPlayer.app/Contents/MacOS/MagPlayer" --doctor
hdiutil detach "/Volumes/MagPlayer"
```

ad-hoc 签名只保证本机运行；对外分发仍需 Apple Developer ID 证书 + 公证（notarization），
否则别人下载后要在「系统设置 → 隐私与安全性」里点「仍要打开」。

### 与 Windows 版的差异

- 播放画面在 Qt 窗口里（libmpv render API + `QOpenGLWindow` 原生 surface），不再另开 mpv 窗口；
  不用 `QOpenGLWidget`：本机 Qt 6.12/macOS 27 上它的图层合成会把控制条倒着复制到顶部且画面全黑。
  「全屏」是 Qt 窗口全屏，控制条自动隐藏，Esc/双击退出。
- 不再需要 Unix socket / 命名管道 IPC：播放、字幕、音轨、进度都直接调 libmpv。
- 需要 libmpv（`brew install mpv` 会一并安装，通常是 `/opt/homebrew/lib/libmpv.2.dylib`）；
  `--doctor` 会检查它是否存在、是否带 render API。
- 找不到 mpv 时提示 `brew install mpv`；会依次找 `desktop/mpv/mpv`、`/opt/homebrew/bin/mpv`、
  `/usr/local/bin/mpv`、`/Applications/mpv.app/Contents/MacOS/mpv` 和 `PATH`。
- 截图用 Qt 自己渲染，不依赖 macOS 屏幕录制权限。

### Windows 兼容性

macOS 专用逻辑都按 `sys.platform == "darwin"` 分支，Windows 走原路径：

- mpv 仍是 `--wid` 嵌入 + Windows 命名管道；IPC 的串行读写逻辑未改。
- HTTP 播放缓存仍是原来的 `cache-secs=40`；macOS 才用 6 秒小缓存。
- 分片优先级/流式等待只在 macOS 改过；Windows 仍用原来的 `prioritize_files([...7])`。
- `MagPlayer.spec` 已还原为 Windows 原版；macOS 打包用独立的 `build_mac.sh`。

新增的 `--doctor` 是可选入口，不影响正常启动；`test_play.py`/`test_mpv.py` 只是测试脚本跨平台化。

### 已验证

- 主界面、电影库界面、中文字体、图标正常（`--shot`）。
- 本地视频播放：进度、暂停、seek、字幕字号/位置/延迟都通过 libmpv 直接生效（`test_play.py`、播放器实测）。
- BT：真实磁力（Ubuntu 24.04 ISO）拿到元数据并下载；本地 HTTP 流 `Range` 返回 206，
  首字节 `CD001`，可跳到 200MB 处读到数据（`test_core.py`）。
- 边下边播：本地 60 秒 6.7MB 种子、限速 250KB/s，播放 8 秒时下载进度 28%、画面已到 5.4 秒；
  拖到 38 秒后继续下载并接着播。全屏走 Qt 窗口全屏，控制条自动隐藏，Esc/双击退出。
  详细测试记录见本机 `reports/2026-12-10-2045-mac本机实测.md`（reports/ 按项目惯例不入库）。
- 格式：`test_formats.py` 覆盖 27 种视频扩展名、12 种字幕扩展名、MIME、HTTP 206/416，全部通过；
  VOB/OGV/ASF/M2TS/MXF 等不再被电影库漏掉。
- 字幕：真实 VobSub 样片（`.idx`+`.sub`）和 PGS 样片（`.sup`）都能被 mpv 识别为 `dvd_subtitle`/`hdmv_pgs_subtitle`
  并选中；`.sub` 会自动改用同名 `.idx`，重复的自动字幕轨会复用已有轨道。
- HDR：HDR10（PQ/bt.2020）样片识别为 `gamma=pq`、`primaries=bt.2020`，开启色调映射时 `tone-mapping=auto`，
  关闭时 `clip`；SDR 样片不受影响。10bit surface 在本机回退 8bit，播放正常。
- 光盘：`hdiutil` 挂载测试 ISO 后能列出 `BDMV/STREAM/00001.m2ts` 并播放，关闭播放器后自动卸载。
- Windows：`桌面端自检.bat` 依次跑环境体检、格式/Range 自检和播放冒烟；本次没有 Windows 实机，只做代码路径审查。

### macOS 打包说明

- DMG 内已用 `desktop/bundle_libmpv.py` 带上 libmpv、mpv 及 47 个 Homebrew 依赖，
  目标机无需安装 Homebrew/mpv；`otool -L` 里不再有 `/opt/homebrew` 引用。
- 构建脚本只交付 `dist/MagPlayer.dmg`，不把 `.app` 文件夹拷回 iCloud/Documents：文件提供器会
  重新写入 `com.apple.FinderInfo`，导致 `codesign --verify` 报错；DMG 里的 app 不受影响。
- 首次运行时 macOS 可能弹「是否允许程序接受传入网络连接」，允许后 BT 才能被外部 peer 连上。
- 播放画面用 `QOpenGLWindow` 原生 surface 嵌入 Qt；不要改回 `QOpenGLWidget`（见上方合成 bug 说明）。

## 安卓版

需要 JDK 17、Android SDK（platform 33 + build-tools 34）、Gradle 8.x。

一键构建（自动找 JDK/SDK/Gradle，签名后把 APK 放到 `dist/`）：

```bash
./build_apk.sh          # 签名 release
./build_apk.sh debug    # debug 包
```

手工构建也行：

```powershell
cd android
# 签名配置：把 keystore.properties.example 复制为 keystore.properties 并填真实口令
# 不建这个文件也能构建，只是产出未签名 apk
# 兼容模式要的 libvlc AAR（88MB）没进仓库，先拉一次：
bash scripts/fetch_libvlc.sh
gradlew assembleRelease
```

产物在 `android\app\build\outputs\apk\release\`。安装后第一次打开可以看内置的四步教程。

播放器行为（2.5）：

- **杜比 / DTS 真的能出声（档 2）**：包里带了 FFmpeg 音频解码器（`nextlib-media3ext`，对应 media3 1.1.1），
  AC3 / EAC3 / DTS / TrueHD 这类手机系统没有解码器的音轨，会交给 FFmpeg 用 CPU 解成 PCM 再交给系统音频输出；
  视频仍然走 MediaCodec 硬解。代价是 APK 多约 5.4MB（arm64 的 libavcodec.so 等）。
  **许可提醒**：这些 so 是第三方预编译的 FFmpeg（LGPL/GPL 取决于其编译选项），分发时要一并遵守 FFmpeg 的许可。
- **解不了就退，不整片失败**：先按「有解码器」起播，真解不了音频会自动重建成无声播放并续上进度，
  屏幕上提示「已切换成无声播放」；杜比 / DTS / TrueHD 这类音轨手机没解码器时就靠这条兜底。
  视频编码不支持（HEVC 10bit / AV1）会单独提示，不再笼统报「不支持这种编码」。
- 打开播放器会同时申请音频焦点、拔耳机自动暂停、播放时屏幕常亮。
- 边下边播时按「当前播放位置」给下载排优先级：播放点附近的分片先到，拖进度条也能很快接上。
- Android 13+ 首次启动会申请读取视频/音频的权限，否则电影库扫不到 /sdcard 上的片子。
- **视频解码兜底（P0）**：系统硬解不支持的编码（HEVC 10bit、MPEG-2、老机器上的 H.264 等）会自动改用 FFmpeg 用 CPU 解，
  观感正常但会发热耗电；设置里「视频软解兜底」可以关掉（关掉后这类片子会直接提示不支持）。
- **播不了会说清楚原因（P1）**：容器不支持（WMV/RMVB 这类）提示「容器本机还不支持」；编码本机没有解码器提示「播不了这个视频编码」；
  起播几秒后既没画面也没报错的（老式编码/坏文件）提示「这个视频本机解不开，建议用桌面版播放」。
- **接着上次看**：本地文件（按路径）和种子里的每一集（按 infohash+第几集）各记各的进度，
  退出或切后台时存一次；下次打开，播到 8 秒以上、离结尾还有 15 秒以上就自动跳回去，提示「从上次 mm:ss 继续播放」。
- **兼容模式兜底**：内置播放器（ExoPlayer）打不开的容器/编码——WMV/ASF、RMVB、VC-1、以及 HEVC 10bit 之外的老格式——
  会弹窗问「换成兼容模式试试？」，点一下就切到 libvlc 播放：画面正常、进度照样记、断点续播也在，
  代价是兼容模式只读外挂字幕（内嵌 PGS/VobSub 也由它自己解），而且 APK 里多带了一套解码库（体积 50MB+）。
- **字幕编码自动认**：`.srt` 不一定是 UTF-8，GBK / GB18030 / Big5 / UTF-16（带不带 BOM 都行）都能认出来，
  不再出现「中文全是乱码」。

### 分发说明（发布 Release 前看）

- 包里的 FFmpeg 是 **LGPL v3** 的预编译库（见 [THIRD-PARTY.md](THIRD-PARTY.md)），发布附件时要保留该文件与 LGPL 全文，
  并在 Release 说明里给出 FFmpeg 源码地址；我们没改 FFmpeg 源码，`.so` 是动态链接的。
- 本工具只提供下载与播放能力，不附带、不托管任何影视内容；请只用于你有权获取的内容，遵守当地法律。
- Gitee 对「磁力 / BT」类项目有审核风险，附件可能被下架；重要发布建议同时留一份在 GitHub Release 或自己的服务器上。

2.5.3 加固（按优先级）：

- **数据不丢**：`tasks.json` / `history.json` 改成原子写（先写 `.tmp` 并 fsync，再改名），每次覆盖前留一份 `.bak`；
  主文件损坏时自动从 `.bak` 恢复，不需要手动清数据。
- **重启接着下**：文件下载优先级（只为当前集下载的设定）会存进任务里，重启 App、重新打开播放器都会自动恢复。
- **BT 默认收敛**：默认「常规」模式（不公开做种、关 DHT 公网），同时下载数默认 3；
  设置页可切换 公开/常规/被动，填并发数、下载/上传限速（KB/s，0 = 不限）。
- **密码加密**：WebDAV 同步密码改用 Android Keystore 加密存储（`EncryptedSharedPreferences`），
  并排除在系统备份/迁移之外；老版本明文密码首次启动会自动迁移并删掉。
- **播放页手势**：双击画面左/右快退/快进 10 秒，长按 2 倍速、松手恢复；顶栏「🔒 锁定」后触摸全部屏蔽，
  得长按画面 0.6 秒才解锁（防误触暂停/退出）。
- **播放结束**：有下一集就提示「3 秒后播下一集」自动续播（`auto_next` 可关），没有就提示播放结束。
- **导出**：设置页「导出任务与观看记录」把任务 + 观看记录 + 站点生成一个 JSON，可直接发微信/邮件备份。
- **更新包校验**：`latest.json` 支持 `apk_sha256`，下载后比对，不一致直接丢弃并换备用源。
- **崩溃可查**：异常写 `files/crash.log`，设置页「关于 → 崩溃日志」能看；「关于」里也加了免责声明。
- **权限引导**：电影库没权限时不再空白，点一下就能去授权，拒绝后直接跳到应用设置页。

### 自更新怎么发版

App 拉仓库根的 `latest.json` 比版本号，发现更高版本就下载 APK 并调起系统安装器：

```json
{
  "version": "2.5.2",
  "apk": "https://gitee.com/xyqjq/mag-player/releases/download/v2.5.2/mag-player-2.5.2.apk",
  "apk_backup": "https://github.com/xyqjq/mag-player/releases/download/v2.5.2/mag-player-2.5.2.apk",
  "pc": "https://gitee.com/xyqjq/mag-player/releases/download/v2.5.2/mag-player-2.5.2-src.zip",
  "pc_backup": "https://github.com/xyqjq/mag-player/releases/download/v2.5.2/mag-player-2.5.2-src.zip",
  "notes": "更新说明"
}
```

App 的运行逻辑（`Updater.java`）：

1. 依次拉 `update_feed`（设置里没暴露，有自定义才用）→ Gitee → GitHub 的 `latest.json`，第一个能解析出
   `version` + `apk` 的清单生效；
2. 版本比本机新就弹窗，点「下载并安装」后先下 `apk`，失败或下载到 0 字节再试 `apk_backup`；
3. 清单里的 `pc` / `pc_backup` 是 PC 源码包地址，给网页/文档用，App 不下载。

发版顺序：改 `VERSION` 和 `android/app/build.gradle` 的 `versionName`/`versionCode` → `./build_apk.sh` →
**Gitee 和 GitHub 各建一个 tag `v<版本>` 的 Release**，两边都上传 `dist/mag-player-<版本>.apk` 和
`dist/mag-player-<版本>-src.zip` → 更新 `latest.json` 里的 `version` / `apk` / `apk_backup` / `pc` / `notes`。
用户装的是同包名同签名的新包，覆盖安装，数据不丢。

## 多设备同步（坚果云 WebDAV）

1. 注册坚果云，在「账户信息 → 安全选项 → 第三方应用管理」里添加一个应用，拿到**应用密码**（不是登录密码）。
2. 桌面版：设置 → 多设备同步 → 同步服务器选「坚果云」，填账号和应用密码，打开「启用同步」，按需勾选同步内容（观看记录 / 收藏 / 站点）。
3. 安卓版：设置 → 多设备同步，填同样的账号和应用密码。
4. 两台设备各点一次「立即同步」即可对齐。之后每次启动、退出会自动同步一次。

说明：

- 云端文件沿用旧目录 `我的文件/磁链影院/`（改名后仍兼容，避免多端同步断开；`history.json` / `favorites.json` / `sites.json`，目录不存在会自动创建）。
- 合并规则：同一条记录按 `updated`（更新时间）取新的那条；收藏和站点按条目合并。
- 密码只保存在本机配置里，不会上传到除你自己的网盘以外的任何地方。

> 同步地址也支持 Nextcloud / 自建 WebDAV：服务器选「自定义」，填完整目录地址（以 `/` 结尾）即可。

## 配置

桌面版配置文件在 `desktop\data\config.json`（首次启动自动生成）：

```json
{
  "download_dir": "data/downloads",
  "max_download_rate": 0,
  "max_upload_rate": 0,
  "sync": {
    "enabled": true,
    "url": "https://dav.jianguoyun.com/dav/",
    "user": "your@email.com",
    "pass": "应用密码",
    "items": { "history": true, "favorites": true, "sites": true }
  }
}
```

`max_download_rate` / `max_upload_rate` 单位 KB/s，0 表示不限速。

安卓版数据在应用私有目录：`Android/data/com.magnet.cinema.standalone/files/`（`downloads/` 是视频，`history.json` 是播放记录，设置存在 SharedPreferences 里）。

## 目录说明

```
sourceCode/
├─ desktop/               Windows 桌面版（Python / PySide6 / libtorrent / mpv）
│  ├─ main.py             程序入口、主窗口、设置与各对话框
│  ├─ engine.py           BT 下载引擎封装（libtorrent）
│  ├─ stream.py           本地 HTTP 流服务，供 mpv 边下边播
│  ├─ player.py           mpv 播放器嵌入、字幕与音效控制
│  ├─ library.py          电影库（海报、收藏、本地视频）
│  ├─ movieui.py          电影库界面
│  ├─ history.py          播放记录 + WebDAV 同步
│  ├─ sync.py             多设备同步（坚果云 WebDAV）
│  ├─ sites.py            站点收藏与搜索模板
│  ├─ translate.py        字幕云翻译
│  └─ test_*.py           本地自检脚本
├─ android/               安卓版（Java / Media3 / jlibtorrent）
│  └─ app/src/main/java/com/magnet/cinema/standalone/
├─ reports/               开发与修复记录
├─ VERSION                当前版本号（发版时改这里）
├─ latest.json            安卓自更新清单（指向最新 Release 的 APK）
├─ build_apk.sh           一键构建签名 APK → dist/
├─ dist/                  构建产物（不入库）
├─ requirements.txt       桌面版依赖
├─ 启动.bat               一键启动桌面版
└─ MagPlayer.spec          PyInstaller 打包配置
```

## 常见问题

- **提示找不到 mpv**：按上面的三个位置放 `mpv.exe`；只下载不播放可以忽略。
- **加了磁力没速度**：看状态是否停在「正在获取元数据」，冷门资源靠 DHT 找 peer 可能要几分钟；打开路由器的 UPnP 会明显变快。
- **拖动进度条后卡一下**：正常，那段数据还没下到，程序正在优先补。
- **播放卡顿/花屏**：编码手机不支持（HEVC 10bit、DTS 音轨常见），换文件或桌面版看。
- **检查更新失败**：Gitee 和 GitHub 两边都没连上（代理/DNS/网络），换个网络再点；不影响下载和播放。
- **同步报 401**：坚果云必须用「应用密码」，不是登录密码；报 404/409 检查目录地址，或用「立即同步」触发自动建目录。
- **同步后记录没变多**：同一条记录按更新时间只留一条，这是预期行为。

## 声明

工具本身只做 BT 协议下载与本地播放，不内置任何资源索引。请只用于你有权下载、观看的内容。


## 已知限制

- Windows 仍没有预编译 exe：需要 Python + mpv，按「Windows 桌面版」两步运行；发版前请跑
  `桌面端自检.bat`（`--doctor`、`test_formats.py`、`test_play.py`）。
- mac DMG 是 ad-hoc 签名、未公证；对外分发需要 Apple Developer 证书，否则部分机器会被 Gatekeeper 拦截。
- Dolby Vision、HDR10+ 动态元数据没有专门样片验证；10bit 输出在 M1 Pro 上实测回退 8bit。
- 音频直通/独占只验证了 mpv 属性，未接 AV 功放实测。
- Linux 的 ISO/IMG 需要手动挂载；自动挂载目前只实现 macOS/Windows。
- PGS/VobSub 只验证了轨道识别和 mpv 选中，没有做逐像素截图比对。
