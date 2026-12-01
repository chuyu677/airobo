# TonyPi 离线开发

双端首版已可本地运行。先按[首版运行与真机测试](FIRST_RUN.md)启动机器人进程与电脑端 harness，即可观察回稳、起身、通信回执及人工位置图。

组员在电脑上复制模板、写自己的脚本，通过 PR 交付创意和预期效果。维护者收到 PR 后检查正确性、安排真机验证并合入。投稿无需搭建仿真环境。

## 当前双端架构

机器人端读取 IMU、舵机反馈及可选的相机滚转估计，在本机完成姿态判断、关节纠偏和前后起身。电脑端通过持久 TCP 连接拉取遥测，更新场地图并记录 RTT。Harness 可以使用固定策略或本地模型提出观察、回稳请求；机器人按观测有效期和当前状态决定是否接受。场地图中的双方位置目前由文件提供，AprilTag 定位留待后续接入。

### 真机验证进度（2026-11-30）

| 项目 | 实测结果 |
|---|---|
| 姿态方向 | 手扶前倾、后倾、左倾和右倾均已验证，四次回正后均恢复就绪。 |
| 倒地起身 | 从静止前趴、仰卧分别启动一次，均执行完原厂动作并由机上确认站稳。从启动到就绪分别为 **6.77 秒、6.46 秒**。前趴起身另有现场独立站起确认。 |
| 主动平衡 | 已验证脚踝着地纠偏方向。一次前倾试验使用 2 号、10 号各 +0.75、−0.75 脉冲/度的俯仰增益，触发 16° 保护时仍未回正。自主回稳尚未通过，测试增益仅用于记录。 |
| 电脑端联调 | SSH 隧道上的真机遥测已打通。地图刷新、过期请求及模型接口已有本地测试；真机地图与决策链路的联合验证、真实模型延迟仍待测。 |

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

## 合入后的动作闭环

电脑端 `agent.live`、动作服务 `motion.onboard_daemon`、AprilTag 视觉和 Qwen/OpenAI/网关适配器已接线，启动方法与模拟验收见 [FULL_CHAIN.md](FULL_CHAIN.md)。原有 `agent.harness` / `transport.robot` 的观察与回稳入口继续保留，协议不同，不应混接。自动测试和模拟闭环通过不等于新动作已完成真机验收。
