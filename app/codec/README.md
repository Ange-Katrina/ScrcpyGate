# H.264 能力探测器

镜像直接包含同目录的 `codec-probe.jar`，服务端无需 Java。探测器使用 Android API 21+，按 scrcpy 3.1 的方式创建默认 AVC 编码器，获取信息后立即释放，不启动采集。硬件标记需要 API 29。设备页悬停码率范围可查看声明支持的宽高和帧率组合，结果不保证持续性能。

服务端用设备 ID、ADB 地址、系统构建指纹和 JAR 内容计算缓存键。数据目录中的 `codec-cache.db` 独立于业务库。缓存有效期为 24 小时，连续在线期间复用内存结果，失败后等待 5 分钟重试。设备更换或升级后可在设备页点击「检测连接」强制刷新。探测期间会临时占用一个编码器实例，资源紧张的设备建议在空闲时检测。设置 `SCRCPY_CODEC_PROBE=0` 并重建容器可关闭。

服务端保留用户配置，将运行目标限制在可用的设备上限以内。无法满足设备最小值时不提高用户目标。显式选择编码器启动失败时，以相同目标码率、默认编码器和自动模式重试一次。已起流后的断线继续由原有恢复流程处理。工作台悬停码率可查看启动参数与接收均值，自动模式下设备最终采用的码率控制策略未知。

## 重新构建

在仓库根目录执行，需 JDK、Android SDK Platform 30 和 Build Tools 34。也可使用 ECJ 3.37.0 和 D8 8.3.37（当前构建）。

```sh
tmp=$(mktemp -d)
platform="$ANDROID_HOME/platforms/android-30/android.jar"
javac -source 8 -target 8 -classpath "$platform" -d "$tmp" app/codec/CodecProbe.java
"$ANDROID_HOME/build-tools/34.0.0/d8" --lib "$platform" --min-api 21 --output app/codec/codec-probe.jar "$tmp/CodecProbe.class"
python -m tools.check_codec
```

真机验收时，在设备页检测连接，确认 H.264 名称、范围和支持模式。选择高于设备上限的有效预设，核对工作台悬停提示和服务日志中的启动目标。用持续运动画面测试横竖屏，检查首帧和重连。多设备并行测试时分别核对设备日志。
