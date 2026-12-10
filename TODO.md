# 待修问题

## 1. 边下边播：缺片时播放器自己跳回 00:00（待修）

**现象**
拖动进度条到还没下完的位置后，画面/进度回到 00:00 重播；用户感知是「拖回开头像卡住 / 跳到中间又跳回去」。

**已确认的事实（真机 vivo V2454A / Android 16）**
- 缺片时 ExoPlayer 会自己发一次 `onPositionDiscontinuity(reason=SEEK, newPos=0)`，日志里**没有**我们代码调用的 `seek(...)`；`AnalyticsListener.onLoadError` 也不触发。
- 服务端把缺片请求提前断开（8s 回 503 或断流）后，播放器依旧 `跳转 reason=1 x -> 0`。
- 缺片本身是真的：某文件 4494 片里缺 425 片（约 106MB），零散分布在片 215 之后；片 0–214（前 56MB）完整。

**修复方向**
1. 在 `PlayerActivity` 的 `onPositionDiscontinuity`（已留 TODO 注释）里区分「用户拖动」与「播放器重置」：
   用户没碰进度条（`seekAtMs` 过期 / 距离上次触摸超过若干秒）且 `oldPos > 10s`、`newPos == 0` 时，seek 回 `lastGoodPos`。
2. 配合 `waitStatus` 横幅说明「正在等这一段」，避免静默跳回。
3. 注意：空洞补上之前会反复跳，需与「没有可用来源」提示一起评估。

**相关文件**
- `android/app/src/main/java/com/magnet/cinema/standalone/PlayerActivity.java`（`onPositionDiscontinuity`、`seek()`、`waitStatus`）
- `android/app/src/main/java/com/magnet/cinema/standalone/StreamServer.java`（`HOLE_WAIT_MS`、503 分支）
- `android/app/src/main/java/com/magnet/cinema/standalone/Engine.java`（`prioritizeRead()`、`logHoles()`、`releasePlayback()`）

## 2. 对端太少（环境问题，非代码 bug）

- 实测 165 个 tracker 只有 `udp://tracker.opentrackr.org:1337` 通，其余全部不可达；连接数常为 0–1 个。
- 已做的缓解：内置 tracker 6→18 个、启动时 `applyTrackersToAll()` 给已有任务补 tracker、对端 <8 时 `forceReannounce()`。
- 根治需要更多可用 tracker / DHT 可用网络，App 侧无法保证。
