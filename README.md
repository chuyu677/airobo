# TonyPi 离线开发

这个仓库供只有一台真机的团队协作。每个人都可以在电脑上读取同一批动作、校准参数和视觉模型，用同一份样例对齐接口。通过离线检查后提交 PR，涉及执行器或实拍性能的结论留到真机联调确认。

## 克隆后先做什么

在仓库根目录执行以下命令。基础检查只使用 Python 3.11 标准库，适用于 Windows、Linux 和 macOS。

```sh
python tools/check_offline.py
python tools/check_offline.py --action bow
```

第一条会校验快照中的 235 个文件，并读取默认挥手动作。预期结果为 11 个关键帧、总时长 3100 ms。第二条应得到鞠躬动作的 7 个关键帧、4000 ms。这里的时长来自动作文件。实际完成时间还取决于执行器和机构。

## 按方向开始

| 方向 | 现状 | 第一项可交付的工作 |
|---|---|---|
| [动作设计](actions/README.md) | 有 79 个参考动作和原厂编辑器源码 | 提交一个自定义就绪动作及可读的关键帧说明 |
| [运控](motion/README.md) | 已验证真机播放，有 IMU 起身示例 | 用模拟执行器跑通正常完成和失稳接管 |
| [摄像头与视觉](vision/README.md) | 已验证 USB 取帧，已有标定参数及轻量模型 | 对输入序列输出带观测时间和有效性的结果 |
| [机器人与电脑连接](transport/README.md) | SSH 调试和原厂视频可用；项目通信层待开发 | 用回环连接验证消息收发、重复请求和回执 |
| [电脑端 Agent 与本地 harness](agent/README.md) | 已约定示例消息；工作环境、运行循环和模型适配待开发 | 用固定策略和模拟时钟跑第一条可复现回放 |

新代码放在对应方向的目录。跨模块先对齐[接口与回放样例](fixtures/README.md)。每次 PR 附离线复现命令、结果和待真机验证的部分，详见[协作流程](CONTRIBUTING.md)。

## 真机参考资料

- [动作数据库](reference/TonyPi/ActionGroups/)、[已装 SDK 源码](reference/HiwonderSDK/hiwonder/)、[原厂动作编辑器源码](reference/TonyPi_PC_Software/)
- [摄像头设置](reference/boot/camera_setting.yaml)、[视觉与起身示例](reference/TonyPi/Functions/)、[视频服务](reference/TonyPi/MjpgServer.py)、[YOLOv5n 参考目录](reference/yolov5/)
- [真机软件版本](reference/runtime.json)和[原始校验清单](reference/SHA256SUMS)。原机为 Raspberry Pi 4B、四核 Cortex-A72、4 GB、64 位 Debian 12。软件清单供复现时参考，基础检查无需安装机器人的整套依赖。

原厂动作播放模块在导入时创建控制板对象。离线读取动作请使用上面的 SQLite 检查工具。把硬件导入放在真机适配器内，这样组员可以在普通电脑上导入和测试自己的模块。参考快照保留原始内容及随附的第三方许可。
