# TonyPi 离线开发

双端首版已可本地运行。先按[首版运行与真机测试](FIRST_RUN.md)启动机器人进程与电脑端 harness，即可观察回稳、起身、通信回执及人工位置图。

组员在电脑上复制模板、写自己的脚本，通过 PR 交付创意和预期效果。维护者收到 PR 后检查正确性、安排真机验证并合入。投稿无需搭建仿真环境。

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
