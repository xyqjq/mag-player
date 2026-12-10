MagPlayer 2.4 · 源码说明
========================================

这是一个双端（Windows PC + 安卓）的磁力下载 / 边下边播 / 字幕 / 海报墙程序。
本压缩包只放**源码与构建配置**，不含编译产物、虚拟环境、安卓 SDK、Gradle 发行包和 mpv 可执行文件（体积原因，下面说明怎么补）。

目录结构
----------------------------------------
MagPlayer-2.4-源码/
├─ desktop/                     PC 端（Python + PySide6 + libtorrent + mpv 内核）
│   ├─ main.py                  程序入口、主窗口、任务表、磁力添加、版本号（VERSION = "2.4"）
│   ├─ engine.py                libtorrent 引擎封装：添加任务、进度、文件列表、缓存状态、peer 数
│   ├─ stream.py                本地 HTTP 流服务：支持 Range，未下载部分等待，供边下边播
│   ├─ player.py                播放窗口：mpv 嵌入、控制条、全屏隐藏、字幕面板（字体/字号/描边/位置）、音效面板
│   ├─ library.py               电影库数据层：片名净化、任务/本地/收藏汇总、用 mpv 抽帧做封面
│   ├─ movieui.py               电影库 UI：海报墙卡片、筛选、右键菜单、封面轮询
│   ├─ sites.py                 资源库/字幕站收藏（增删改、搜索 URL 模板）
│   ├─ history.py               播放记录（本地 JSON，支持导出/导入同步）
│   ├─ translate.py             字幕翻译接口封装
│   ├─ icon.ico                 图标
│   └─ test_*.py                几个自测脚本（可选，不参与打包）
├─ android/                     安卓端（Java + Media3/ExoPlayer + 原生 libtorrent .so）
│   ├─ settings.gradle
│   ├─ build.gradle
│   ├─ gradle.properties
│   ├─ keystore.properties.example  本地签名口令模板（复制成 keystore.properties 后填真实口令；两者都不入库）
│   └─ app/
│       ├─ build.gradle         版本号在这里（versionCode 24 / versionName "2.4"）
│       └─ src/main/
│           ├─ AndroidManifest.xml        组件登记（2.4 修的就是这里：补 `.SitesActivity`）
│           ├─ java/com/magnet/cinema/standalone/
│           │   ├─ MainActivity.java       主页：磁力输入、任务列表、各功能入口
│           │   ├─ Engine.java             libtorrent JNI 封装
│           │   ├─ StreamServer.java       手机内置流服务（Range + 未下载轮询等待）
│           │   ├─ PlayerActivity.java     播放页：全屏隐藏、字幕字体/字号/位置/描边、音效、字幕站跳转
│           │   ├─ SitesActivity.java      资源库/字幕站页面（2.4 补登记的那个）
│           │   ├─ LibraryActivity.java    电影库海报墙（3 列网格）
│           │   ├─ MovieLib.java           电影库数据层 + 封面
│           │   ├─ FilesActivity.java      种子内文件列表 → 选择播放
│           │   ├─ HistoryActivity.java    播放记录
│           │   ├─ SettingsActivity.java   设置（下载目录、同步等）
│           │   ├─ DownloadService.java    前台下载服务（保活 + 通知）
│           │   ├─ Sync.java / WebDav.java 多端同步（WebDAV）
│           │   ├─ HistoryStore.java       本地记录存储
│           │   ├─ SrtParser.java          SRT/ASS 解析与时间轴处理
│           │   ├─ IoUtil.java / Task.java / App.java / Sites.java
│           ├─ res/layout/*.xml            全部界面布局
│           ├─ res/drawable/*.xml          背景、胶囊、输入框等样式
│           ├─ res/values/                 颜色、主题、字符串
│           └─ jniLibs/{arm64-v8a,armeabi-v7a}/libtorrent 相关 .so（编译必需）
└─ README.md / requirements.txt（旧版脚手架，可忽略）

PC 端怎么跑起来
----------------------------------------
1. Python 3.10+（开发用 3.12）。
2. 装依赖：
   pip install PySide6 libtorrent
3. 补 mpv：下载 Windows 版 mpv（开发用 v0.42.0-269），把整个 mpv 文件夹放到 desktop/mpv/，
   保证 desktop/mpv/mpv.exe 存在。程序通过 libmpv 子进程 + IPC 控制播放，没有它只能下载不能播。
   查找顺序：程序目录 mpv\mpv.exe → 系统 PATH 里的 mpv → C:\Program Files\mpv\mpv.exe 等常见安装位置；
   一个都找不到时，主窗口顶栏会显示「⚠ 没找到 mpv」，点「电影库/播放」会弹窗说明缺什么，不会直接崩。
4. 运行：
   cd desktop
   python main.py
   自测：python main.py --selftest（打印 SELFTEST window-ok）
        python main.py --playtest（打印 mpv_ok=True 即播放链路正常）

PC 端怎么打成 exe
----------------------------------------
cd desktop
python -m PyInstaller --noconfirm --windowed --name "MagPlayer" --icon "icon.ico" ^
  --add-data "mpv;mpv" --add-data "icon.ico;." ^
  --exclude-module PySide6.QtQml --exclude-module PySide6.QtQuick --exclude-module PySide6.Qt3DCore ^
  --exclude-module PySide6.QtMultimedia --exclude-module PySide6.QtWebEngineCore ^
  --exclude-module tkinter --exclude-module pytest main.py
产物在 desktop/dist/MagPlayer/（onedir 模式，必须带 mpv 文件夹）。

安卓端怎么编译
----------------------------------------
需要：JDK 17、Android SDK（platform 33 + build-tools 34）、Gradle 8.7（AGP 8.5.2）。
0. 签名（仓库里不含签名库和口令）：
   cp android/keystore.properties.example android/keystore.properties，填上 storePassword / keyPassword；
   把你自己的 keystore.jks 放到 android/ 下。没有这两个文件也能构建，只是产物是未签名包。
1. 配环境变量：ANDROID_HOME / ANDROID_SDK_ROOT 指向 SDK 目录。
2. 在 android/ 下执行：
   gradle :app:assembleRelease
   （若 gradle 启动器误判 JAVA_HOME，可直接用 java 调 launcher：
     java -Xmx1500m -classpath <gradle>/lib/gradle-launcher-8.7.jar org.gradle.launcher.GradleMain --no-daemon :app:assembleRelease）
3. 产物：android/app/build/outputs/apk/release/app-release.apk
   验签：apksigner verify app-release.apk

多设备同步（坚果云 / WebDAV）
----------------------------------------
PC：设置 →「多设备同步…」。
安卓：设置 →「多设备同步（WebDAV / 坚果云）」。
两端填同一组：
  同步服务器：https://dav.jianguoyun.com/dav/   （Nextcloud/自建填自己的地址，以 / 结尾）
  账号：坚果云登录邮箱
  密码：坚果云「账户信息 → 安全选项 → 第三方应用管理 → 添加应用」生成的应用密码（不是登录密码）
勾上「启用」并保存即可。PC 在启动和退出时各自动同步一次，安卓在打开 App 时自动同步一次；
也可以随时点「立即同步」/「立即同步观看记录」。
同步内容（可分别开关）：
  - 观看记录：云端 磁链影院/history.json（旧目录名，保持兼容），按 id（任务key:文件序号）取 updated 较新的一条合并。
  - 收藏：云端 磁链影院/favorites.json（旧目录名，保持兼容），按 magnet 取新者；本机取消收藏会记墓碑，不会被其它设备同步回来。
  - 站点：云端 磁链影院/sites.json（旧目录名，保持兼容），按 url 去重取并集。
时间戳 PC 端是秒、安卓端是毫秒，合并时自动换算。应用密码只保存在本机配置里，不会进代码仓库。

改版本号
----------------------------------------
- PC：desktop/main.py 顶部 VERSION
- 安卓：android/app/build.gradle 里 versionCode / versionName

几个实现要点（二次开发看这里）
----------------------------------------
- 边下边播：PC 是 stream.py 起本地 HTTP（Range + 未下载等待 120ms 轮询），播放器读 http://127.0.0.1:port/...；
  安卓是 StreamServer.java 做同样的事，PlayerActivity 判断“未下完走流、已下完走本地文件”。
- 全屏隐藏功能栏：PC 把控制条整体包进一个容器，进全屏时隐藏它和字幕/音效面板，单击画面切换显隐（不用鼠标移动，
  否则原生 mpv 子窗口的 mouseMove 会不断重置计时器）；安卓用沉浸式全屏 + 隐藏顶栏/面板。
- 字幕样式：PC 走 mpv 属性（sub-font / sub-font-size / sub-border-size / sub-color / sub-pos），
  安卓走 TextView 的 Typeface + setTextSize + 位置偏移。
- 字幕时间轴：早/晚 0.5s 是对当前句时间做平移；「对齐当前句」按播放进度重排当前句起点。
- 电影库封面：PC 用 mpv 抽帧生成 jpg 缓存在 data/；安卓用 MediaMetadataRetriever 抽帧。

已知限制
----------------------------------------
- 杜比/DTS 属于片源编码 + 硬件解码能力，软件层只能做环绕/低音/动态均衡这类滤镜。
- 安卓端为通用 APK，未做真机长期验证；2.4 修的是「资源库」未在清单登记导致的闪退。
- 多文件种子（一整季那种）播放时默认「只下当前这一集」，其它文件优先级被置 0（不下），
  这是为了省流量、也让当前集更快就绪；要整包下载，在播放页/文件列表点「恢复整包下载」。
  单文件种子不受影响。