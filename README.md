# TonyPi 机器人格斗开发

面向中山大学人形机器人格斗比赛，采用机器人端感知与动作执行、电脑端决策的双端架构。当前已接通 **AprilTag 观测 → 电脑策略/模型决策 → TCP 请求 → 机器人仲裁与动作播放 → 回执与下一轮观测**。

**更新于 2026-12-02：软件链路与模拟验收已通过，新增独立 DeepSeek 模拟决策演示；真实 AprilTag 参数、模型服务和新动作的真机联合验收仍待完成。**

## 快速开始：在电脑上跑通动作链路

使用 Python 3.11 或更高版本，在仓库根目录打开两个终端。此示例不连接机器人、不打开摄像头、不调用付费模型。

终端一启动模拟机器人和合成目标：

```sh
python -m motion.onboard_daemon --sim --sim-target --host 127.0.0.1
```

终端二运行固定策略，完成 30 轮并保存日志：

```sh
python -m agent.live --host 127.0.0.1 --samples 30 --log local/full-chain.jsonl
python agent/analyze_log.py local/full-chain.jsonl
```

模拟 IMU 连续稳定约 600 ms 后进入就绪状态；合成目标距离为 0.2 m，随后可看到 `attack` 请求和 `accepted/completed` 回执。仅使用 `--sim` 而不加 `--sim-target` 时目标未知，固定策略保持 `hold`。结束机器人进程使用 Ctrl+C。

真机接入、SSH 隧道、模型配置和异常行为见 **[完整链路运行手册](FULL_CHAIN.md)**。

## 两套运行入口

| 用途 | 电脑端 | 机器人端 | 默认端口与协议 |
|---|---|---|---|
| AprilTag 与动作决策闭环 | `python -m agent.live` | `python -m motion.onboard_daemon` | 9090；`frame_id/capture_ms`；hold、转向、接近、攻击等 |
| 原有姿态、恢复与遥测验证 | `python -m agent.harness` | `python -m transport.robot` | 8765；`seq/capture_s`；observe/steady |

两套协议不可混接，两个机器人服务不能同时控制板卡。原有遥测、人工位置图和姿态验证步骤见 [FIRST_RUN.md](FIRST_RUN.md)。人工位置图仍由 JSON 提供，AprilTag 输出的是相机坐标系中的相对目标位置，不等于双方的全场定位。

无需网络的事件回放入口单独保留：

```sh
python agent/replay.py fixtures/session.jsonl
```

## 当前模块与能力

| 模块 | 职责 |
|---|---|
| [电脑端决策](agent/README.md) | 固定策略、Qwen/OpenAI/自定义网关适配、异步结果有效期检查、日志与重连 |
| [通信](transport/README.md) | 会话与帧引用、请求去重、按序回执、消息校验和流量限制 |
| [机器人仲裁与执行](motion/onboard_daemon.py) | IMU 就绪门控、倒地抢占、逐帧动作播放、请求取消及执行前有效期复查 |
| [AprilTag 视觉采集](vision/runtime.py) | 独立采集线程、标定与位姿转换、带时间信息的目标观测、过期或丢失时返回未知 |
| [动作设计](actions/README.md) | 通过模板编排和导出 `.d6a` 动作 |

每个动作请求持有独立取消标志；倒地恢复后不会补执行旧请求。客户端默认自动重连、逐行保存日志并限制请求频率，机器人和电脑端的历史缓存均有容量上限。`completed` 表示命令序列播放完成，实际站稳与动作效果仍需传感器及现场确认。

### AprilTag 与模型接入

真机目标识别采用 AprilTag。配置模板为 [vision/apriltag.example.json](vision/apriltag.example.json)，需要填写 **标签 ID、实测边长、相机标定文件及对应分辨率**。模板中的空值会阻止启动，避免使用未经确认的目标参数。

电脑端通过 `--provider fixed/qwen/openai/gateway` 选择决策来源。模型接收机上提取的结构化目标位置与本体状态，本入口不发送原始图像。密钥只放环境变量；OpenAI 模型名须显式指定为账号实际可用的 API 模型。详细命令见 [模型决策配置](FULL_CHAIN.md#模型决策)。

## 验证状态与待办

### 独立 DeepSeek 决策演示

[DeepSeek 演示](tools/deepseek_demo_decisions.py)使用合成观测选择 `hold/stand/wave`，只打印模拟执行结果，不连接机器人，也未接入 `agent.live`。本地门控会拦截状态不允许的动作，过期结果或模型异常会回退为 `hold`。

```sh
python tools/deepseek_demo_decisions.py
python -m unittest discover -s tests -p test_deepseek_demo.py -v
```

第一条使用固定响应，无需密钥或联网。显式添加 `--live` 并设置环境变量 `DEEPSEEK_API_KEY` 后才调用真实模型服务，可能产生 API 费用；机器人执行仍为模拟。`--max-age` 设置观测有效期，超时返回的决策会丢弃。它不保证整个网络调用在该时限内返回。`--direct-keepalive` 仅用于 live 模式，会绕过系统代理复用直连 HTTPS。

13 项离线回归覆盖状态门控、过期决策、畸形响应、网络异常、响应大小上限和重试边界，并已纳入下面的全量回归入口。默认网络路径不自动重试；直连路径只允许在发送请求前的 TLS 握手 EOF 后重试一次。

### 完整链路

截至本次更新，干净提交快照中 **86 项自动化测试通过**，并完成 **235 次遥测回环**和 **235 个参考文件校验**。覆盖内容包括 DeepSeek 演示的 13 项离线回归、双进程模拟启动、AprilTag 位姿到两种模型 HTTP 协议再到动作分发、倒地竞争、过期请求、断线恢复、畸形消息隔离及 520 轮历史容量检查。

这些测试使用模拟检测结果、本机模型服务与执行器，不代表真实摄像头、付费模型或新动作已经完成真机验收。后续需要完成：

- 提供并核对 AprilTag 参数、相机方向与标定，验证标签遮挡、测距和采集延迟。
- 测量真实模型与网络延迟，验收真机上的决策—动作联合运行。
- 验收新动作的稳定性；主动平衡尚未通过，完整场地边界识别仍待完善。

运行全部回归（测试环境需安装 NumPy、Pillow；真机视觉另外需要 OpenCV 和 Hiwonder SDK）：

```sh
python tools/check_full_chain.py
```

## 历史真机验证（2026-11-30）

| 项目 | 实测结果 |
|---|---|
| 姿态方向 | 手扶前倾、后倾、左倾和右倾均已验证，四次回正后均恢复就绪。 |
| 倒地起身 | 从静止前趴、仰卧分别启动一次，均执行完原厂动作并由机上确认站稳。从启动到就绪分别为 **6.77 秒、6.46 秒**。前趴起身另有现场独立站起确认。 |
| 主动平衡 | 已验证脚踝着地纠偏方向。一次前倾试验使用 2 号、10 号各 +0.75、−0.75 脉冲/度的俯仰增益，触发 16° 保护时仍未回正。自主回稳尚未通过，测试增益仅用于记录。 |
| 电脑端联调 | SSH 隧道上的真机遥测已打通。地图刷新、过期请求及模型接口已有本地测试；真机地图与决策链路的联合验证、真实模型延迟仍待测。 |

## 团队协作

组员复制模板、编写脚本，通过 PR 交付创意和预期效果。维护者负责检查、安排真机验证并合入。投稿无需搭建仿真环境，也不要求组员自行运行仿真。

## 从哪份模板开始

| 方向 | 可以复制修改的入口 | 脚本要表达什么 |
|---|---|---|
| [动作设计](actions/README.md) | [举手致意](actions/template_greeting.py) | 用姿态、顺序、停顿和时长写一个动作 |
| [运控](motion/README.md) | [恢复后重新就绪](motion/template_recovery.py) | 给定本体状态，判断应等待还是允许新动作 |
| [摄像头与视觉](vision/README.md) | [识别边界色带](vision/template_boundary.py) | 给一张图片，返回观察到的边界或未知 |

复制脚本到同一目录并改名。提交时说明一个例子和你希望看到的结果，详见[协作流程](CONTRIBUTING.md)。双端程序说明见[通信](transport/README.md)和[电脑端 harness](agent/README.md)。

## 收到 PR 后可做的基础检查

在仓库根目录执行以下命令。基础检查只使用 Python 3.11 标准库，适用于 Windows、Linux 和 macOS。

```sh
python tools/check_offline.py
python tools/check_offline.py --action bow
```

第一条会校验快照中的 235 个文件，并读取默认挥手动作。预期结果为 11 个关键帧、总时长 3100 ms。第二条应得到鞠躬动作的 7 个关键帧、4000 ms。这里的时长来自动作文件。实际完成时间还取决于执行器和机构。

## 真机参考资料

- [动作数据库](reference/TonyPi/ActionGroups/)、[已装 SDK 源码](reference/HiwonderSDK/hiwonder/)、[原厂动作编辑器源码](reference/TonyPi_PC_Software/)
- [摄像头设置](reference/boot/camera_setting.yaml)、[视觉与起身示例](reference/TonyPi/Functions/)、[视频服务](reference/TonyPi/MjpgServer.py)、[YOLOv5n 参考目录](reference/yolov5/)
- [真机软件版本](reference/runtime.json)和[原始校验清单](reference/SHA256SUMS)。原机为 Raspberry Pi 4B、四核 Cortex-A72、4 GB、64 位 Debian 12。软件清单供复现时参考，基础检查无需安装机器人的整套依赖。

原厂动作播放模块在导入时创建控制板对象。离线读取动作请使用上面的 SQLite 检查工具。把硬件导入放在真机适配器内，这样组员可以在普通电脑上导入和测试自己的模块。参考快照保留原始内容及随附的第三方许可。
