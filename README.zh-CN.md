# Trace-Aligned Testing · 录像与日志对齐测试

[English](README.md) · [技能入口](skills/trace-aligned-testing/SKILL.md) · [联录方法](skills/trace-aligned-testing/references/capture.md) · [对时与格式](skills/trace-aligned-testing/references/alignment.md)

**日志里有一个尖峰，录像该从第几秒看？** 这套 Agent Skill 帮你用好已有录像和采样记录。需要重新实测时，让智能体把录制、采样、对时和收尾接起来，把操作手感等确实需要人判断的部分留给测试者。

![合成示例中，录像第 8.40、8.62 和 18.25 秒有三处慢帧，合并后仅需优先复核两段，共 4.22 秒。](docs/review-windows.svg)

## 先试一次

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

## 安装

在 Codex 里把这句话交给内置安装技能。

```text
$skill-installer install https://github.com/wzhs-114/trace-aligned-testing/tree/main/skills/trace-aligned-testing
```

手动安装只需将 [`skills/trace-aligned-testing`](skills/trace-aligned-testing) 目录复制到 `$CODEX_HOME/skills/`，通常是 `~/.codex/skills/`。如已有同名版本，先检查本地修改。列表没有刷新时重启 Codex。其他支持 Agent Skills 的宿主也可以使用这份独立目录。合成样例和测试留在仓库中。

### 装好后可以这样问

> **有现成证据时**　用 $trace-aligned-testing 看这场测试的录像和帧耗时，告诉我优先看哪几秒、哪些结论还缺对照，先别让我重跑。

> **准备实测时**　用 $trace-aligned-testing 设计一次测试，看看录屏会不会影响帧稳定性。给我最小对照和简短操作卡，只出方案。

> **给项目接联录时**　用 $trace-aligned-testing 把现有手柄采样器和 OBS 接成一次启停。中途掉线保留已经采到的信号，先别真的开录。

技能指导智能体复用项目里的录制与采样接口。附带的[命令行工具](skills/trace-aligned-testing/scripts/align.py)只做离线对时，读入时钟文件和 CSV 后将结果打印到终端。它不联网、不需要 OBS 密码，也不会启动录制或改动原件。

如果项目已有 OBS 状态接口，可选用 [AnchorLog](skills/trace-aligned-testing/scripts/anchors.py) 给每次查询记录时钟中点、录制时长和往返时间。由原项目负责连接、启停和识别分段，[接入示例](skills/trace-aligned-testing/references/capture.md#optional-python-adapter)可以直接参考。

## 换成自己的数据

每段录像都要有自己的时间锚点，事件与锚点要使用同一个单调时钟原点。支持已有的 `sync.json`、`recording.json` 或按约定整理的时钟 CSV。第二个例子用微秒记录按键，特意放进了早于录像和晚于片尾的事件。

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

采用 [MIT 许可](LICENSE)。反馈问题时建议只附最小合成时钟和几条示例事件，真实录像、私人窗口标题和凭据请留在本地。
