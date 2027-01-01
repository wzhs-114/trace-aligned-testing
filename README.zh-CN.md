# Trace-Aligned Testing · 实机测试与多源联录

[English](README.md) · [技能入口](skills/trace-aligned-testing/SKILL.md) · [联录方法](skills/trace-aligned-testing/references/capture.md) · [对时与格式](skills/trace-aligned-testing/references/alignment.md)

**你负责复现问题，Agent 在后台同步录屏、采集数据，自动把日志和录像对齐。**

比如，关地图时偶尔会卡一下。连着试了十次，只有一次卡了。是哪一次？当时游戏进程在忙什么？

> 用 $trace-aligned-testing 帮我查一下。用 OBS 录游戏画面，同时记下帧耗时和游戏进程的资源占用。准备好了叫我，我来开关几次地图。

装好这个 Skill 后，Codex 会先检查本机工具，确认录制范围，再统一启停 OBS 和采样器。你不用切出游戏，也不用把监控数字叠在画面上。测完直接跳到报告标出的几秒钟，对着日志看，卡的那次和流畅的那次差在哪儿。

手柄偶尔没反应，可以一起看按键、USB 插拔和触觉信号。游戏静音后网页还有声音，可以分开查游戏和网页的音频会话。只看显卡温度时，单独记温度就行。

实机采集主要支持 Windows。录像可选，有现成日志也可以直接分析。

## 安装

在 Codex 里把这句话交给内置安装技能。

```text
$skill-installer install https://github.com/wzhs-114/trace-aligned-testing/tree/main/skills/trace-aligned-testing
```

手动安装只需将 [`skills/trace-aligned-testing`](skills/trace-aligned-testing) 目录复制到 `$CODEX_HOME/skills/`，通常是 `~/.codex/skills/`。如已有同名版本，先检查本地修改。列表没有刷新时重启 Codex。其他支持 Agent Skills 的宿主也可以使用这份独立目录。合成样例和测试留在仓库中。

### 也可以这样用

> 用 $trace-aligned-testing 看这次测试的录像和帧耗时日志。先告诉我哪几秒值得看，缺什么数据再说。

> 用 $trace-aligned-testing 设计一组对照，看看开录屏会不会影响帧率稳定性。先给方案，暂时不开录。

> 用 $trace-aligned-testing 把现有手柄采样器和 OBS 接成一次启停。中途掉线也要保留已经采到的数据。

## 只开这次用得上的采集器

**默认后台采集。** 智能体通过命令行、日志或只读接口取数，保留游戏焦点和用户原有的显示设置。只有用户明确要求时才打开监控界面或叠加层。需要录像时，授权后通过 OBS 后台接口联录，用时间戳对齐数据，无需把读数叠在画面里。

```sh
python skills/trace-aligned-testing/scripts/capture.py doctor
python skills/trace-aligned-testing/scripts/capture.py record --help
```

`doctor` 检查本机可用接口，不启动采集。`record` 只加载 `--collect` 选中的模块。可以只看进程，也可以让多个采集器共用一次启停。录像、手柄输入、触觉电平、音频会话和系统级跟踪需要明确授权，缺失的依赖不会自动安装。

| 想弄清什么 | 可选模块 | 需要注意 |
| --- | --- | --- |
| 是游戏提交帧慢，还是录制掉帧？ | [frames](skills/trace-aligned-testing/references/frames.md) + [process](skills/trace-aligned-testing/references/windows-metrics.md) | PresentMon 2.x 采指定进程。进程统计包括 CPU、内存、I/O 和可用的 GPU 计数器。 |
| 是否存在持续升温或降频？ | [hardware](skills/trace-aligned-testing/references/windows-metrics.md#hardware-sensors) | 优先读取 RTSS 当前面板的硬件数据。预检找不到所需读数时，再检查已运行的 MSI Afterburner。传感器刷新速度和帧率不同。 |
| 按键漏读、手柄掉线还是触觉异常？ | [gamepad + usb + haptics](skills/trace-aligned-testing/references/controller.md) | 有线 DualSense / Edge 输入需要 `hidapi`。USB 插拔可独立观察。可选 HapticTrace 引擎读取左右触觉通道，只保存分块统计。 |
| 哪一路音频仍有信号？ | [audio](skills/trace-aligned-testing/references/audio.md) | 可读指定进程的会话峰值、音量和静音状态。可选网页音频调查台适配器区分方舟和终末地的主程序与网页音频服务。 |
| 需要分析 USB 传输、线程等待或文件访问？ | [usbtrace](skills/trace-aligned-testing/references/usb-trace.md) · [wpr / ProcMon](skills/trace-aligned-testing/references/system-traces.md) | 两种 ETW 追踪都覆盖整机。ProcMon 使用已筛选的 CSV 导出。 |
| 需要看见或听见那个瞬间？ | [obs](skills/trace-aligned-testing/references/obs.md) | 连接本机已运行的 OBS，要求 obs-websocket 5.5+ 和可选包 `websockets>=15`。已有录制不接管。 |

实机接口以 Windows 为主。请先看[执行与恢复说明](skills/trace-aligned-testing/references/runner.md)。开始测试时等到 `Ready`，结束后保留原始记录和 `session.json`。首次复盘生成 `review.json`，以后可以调整阈值重新计算。运行目录、真实录像和原始 ETL 请保留在本地。

### 只用 RTSS 能记录显卡温度吗？

可以，只要 RTSS 正在运行，OverlayEditor 仍把显卡温度写入共享内存。游戏内面板可以保持隐藏。先检查实际读数，确认后再录。同一段采集始终使用同一来源。

```sh
python skills/trace-aligned-testing/scripts/capture.py doctor --collect hardware --hardware-require gpu_temp_c
python skills/trace-aligned-testing/scripts/capture.py record --collect hardware --hardware-require gpu_temp_c --duration 15 --out runs/thermal-01
```

看预检的 `source`、`metrics` 和回退原因 `fallback`。要限定为 RTSS，在两条命令中都加 `--hardware-source rtss`。检测到 RTSS 附带的 PresentMon 后，仍需单独检查硬件面板。Skill 不附带监控软件、驱动或面板文件，不会启动或配置它们。缺少工具时，先看[环境检查和上游下载入口](skills/trace-aligned-testing/references/windows-metrics.md#hardware-sensors)。

### 可选工具怎么接入

普通离线复盘无需下载其他工程。实时触觉可以指定解压后的 [HapticTrace v0.2.0](https://github.com/wzhs-114/HapticTrace/releases/tag/v0.2.0) 根目录。实时音频计量需要 `pycaw`、`comtypes` 和 `psutil`。只测一个进程时无需网页音频工具，自动区分游戏与网页会话时另需[兼容版调查台源码](https://github.com/wzhs-114/arknights-web-audio-qa/tree/1ecc066362d4e21fbb70734663c9e14e0c95819f)。

```powershell
python skills/trace-aligned-testing/scripts/capture.py doctor --collect haptics --haptictrace "C:\Tools\HapticTrace"
python skills/trace-aligned-testing/scripts/capture.py doctor --collect audio --audio-profile endfield --audio-qa "C:\Tools\arknights-web-audio-qa"
```

把示例路径换成本机目录，用装有相应依赖的同一个 Python 运行预检和采集。路径可以按次提供，或通过 [`link` 命令](skills/trace-aligned-testing/references/optional-tools.md)登记到个人目录。适配器会校验所用源码，跳过外部界面和音量控制。无需同时打开两个工作台。

## 离线示例 · 从帧耗时找到录像时间

![合成示例中，录像第 8.40、8.62 和 18.25 秒有三处慢帧，合并后仅需优先复核两段，共 4.22 秒。](docs/review-windows.svg)

在仓库根目录运行这条命令。只用 Python 3.10 或更新版本的标准库，示例数据全部为合成数据，无需 OBS、账号或录像。

```sh
python skills/trace-aligned-testing/scripts/align.py examples/hitch/clock.json examples/hitch/frames.csv --metric frame_ms --at-least 50 --label-col phase
```

这个例子中，采样器比录像早启动了 2 秒。采样时间 10.400 秒对应录像 8.400 秒。按示例里的 50 毫秒阈值，有 3 条帧耗时记录值得检查。每条前后各留 1 秒，重叠的部分合在一起看。

| 录像复核区间 | CSV 记录号（含表头） | 要看什么 |
| --- | --- | --- |
| 7.400–9.620 秒 | 4、5 | 转动视角时有两帧耗时偏高，相隔 220 毫秒 |
| 17.250–19.250 秒 | 7 | 关闭地图时有一帧耗时偏高 |

30 秒录像里，**优先看这 4.22 秒**。这只说明日志提示哪些位置值得看。画面有没有卡住，还得看录像。要判断卡顿是否由录屏引起，还要拿只开采样器的同路线对照。[查看原始示例](examples/hitch)，或在命令末尾加 `--json` 获取每条事件、风险提示及原始记录号。

## 试试多源复盘

```sh
python skills/trace-aligned-testing/scripts/capture.py review examples/joined
```

[这份合成记录](examples/joined)有一段预热、10 秒正式测量和一段收尾。默认会列出两个窗口，共 **1.660 秒**。第二段里，USB 移除通知出现在估算录像时间 7.340 秒，75 毫秒慢帧的呈现调用在 7.400 秒，设备在 7.700 秒再次出现。加 `--json` 可以定位到 `process.csv` 第 8–10 条记录。

这足以决定回看哪一段。要验证设备断开有没有导致卡顿，仍需对照。这个示例只提供采样表和模拟时钟，所以会出现“录像未核实”和“时长未知”两条提示。

### 手柄漏读和 USB 掉线怎么区分？

```sh
python skills/trace-aligned-testing/scripts/capture.py review examples/controller
python skills/trace-aligned-testing/scripts/capture.py controller examples/controller --window-ms 24
```

[这段合成输入](examples/controller)里，相邻两次主机读取隔了 **40 毫秒**。恢复时圆圈键已经按下，无法确定按下时刻，所以程序只计入另外两次能确认的按键。USB 观察期间没有收到移除通知。第二条命令还能检查按键附近的触觉块。这里没有录像时钟，报告只给采样时间。

### 按键、触觉和声音都能对上吗？

以下两条命令只读取合成记录。只装了 Skill 的用户可以把示例目录替换为自己的采集目录。

```sh
python skills/trace-aligned-testing/scripts/capture.py review examples/feedback
python skills/trace-aligned-testing/scripts/capture.py audio examples/audio-qa --video-range 0.05 0.10
```

- [联录示例](examples/feedback)优先回看录像的 **0.115–0.185 秒**。主机在 0.140 秒读到按键，0.150 秒的触觉块有信号，同时网页会话峰值越过阈值。三路时间邻近，只能帮助定位。要判断实际震感和听感还需独立验证。
- [音频调查台导出](examples/audio-qa)用录像秒数选取左闭右开区间。主会话两次采样有一次超过阈值，当时 Windows 静音开关已打开。网页会话两次都超过阈值。去掉时间限制还能看到一次缺测。加 `--json` 查看具体会话和行号。

## 换成自己的数据

也可以独立复用项目里的采样接口。附带的[命令行工具](skills/trace-aligned-testing/scripts/align.py)只做离线对时，读入时钟文件和 CSV 后将结果打印到终端。它不联网、不需要 OBS 密码，也不会启动录制或改动原件。

如果项目已有 OBS 状态接口，可选用 [AnchorLog](skills/trace-aligned-testing/scripts/anchors.py) 给每次查询记录时钟中点、录制时长和往返时间。由原项目负责连接、启停和识别分段，[接入示例](skills/trace-aligned-testing/references/capture.md#optional-python-adapter)可以直接参考。

每段录像都要有自己的时间锚点，事件与锚点要使用同一个单调时钟原点。支持已有的 `sync.json`、`recording.json` 或按约定整理的时钟 CSV。下面的例子用微秒记录按键，特意放进了早于录像和晚于片尾的事件。

```sh
python skills/trace-aligned-testing/scripts/align.py examples/input/clock.csv examples/input/presses.csv --time-col pad_us --unit us --label-col button --duration-s 6
```

- [采集方法](skills/trace-aligned-testing/references/capture.md)讲怎么做短试录、控制录屏开销、减少手动打点，以及中断时该保留什么。
- [对时说明](skills/trace-aligned-testing/references/alignment.md)列出输入格式、偏移量算法和复核提示。暂停、分段和重连都要重新锚定。时钟之间没有可靠联系时，分开报告。
- [复盘样例](docs/review.md)展示有锚点、缺锚点和需要补对照时的判断边界。缺测不等于零，驱动层时间戳也无法单独证明真实的端到端延迟。

## 来历与验证

这份技能来自两次联录实践，分别是 [HapticTrace 手柄测试台](https://github.com/wzhs-114/HapticTrace) 和[游戏网页音频 QA 调查](https://github.com/wzhs-114/arknights-web-audio-qa)。[设计参考](docs/review.md#design-influences)列出了借鉴的测试方法和协议。

```sh
python -B -m unittest discover -s tests -v
```

想验证 Windows 实际采集链路，可以按[复测说明](docs/windows-validation.md)运行 `python -I -B tests/windows_smoke.py --out runs/warp-01`。它创建一个隐藏的图形测试进程，周期性制造慢帧，用真实的 PresentMon 和进程计数器采样，再对比首次报告与离线复算结果。可选的模拟 OBS 和 USB 连接监听彼此独立，无需启动游戏或录制桌面。

采用 [MIT 许可](LICENSE)。反馈问题时建议只附最小合成时钟和几条示例事件，真实录像、私人窗口标题和凭据请留在本地。
