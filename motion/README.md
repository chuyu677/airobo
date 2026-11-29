# 运控

**从这里复制：[恢复后何时重新就绪](template_recovery.py)。** 在 `motion/` 下另存脚本，保留 `decide(posture, stable_ms, recovering)` 入口。输入分别表示姿态、连续站稳毫秒数、是否处于恢复阶段。返回 `hold` 表示暂缓新动作，`ready` 表示允许接收新动作。函数只表达决策，由后续机上执行器落实。

模板展示一个创意：恢复后先站稳一小段时间，再交还动作控制权。持续站稳 200 ms 时返回 `hold`，持续站稳 700 ms 时返回 `ready`。600 ms 是待试参数。可以改等待时间、未知姿态的处理，或增加一种恢复条件。需要新传感器输入时，说明它的单位和数据缺失时的处理方式。

**PR 交什么？** 提交自己的决策函数，附一个“遇到什么情况 → 希望机器人怎样回应”的例子。维护者可直接调用函数或运行 `python motion/template_recovery.py` 查看示例，再决定如何上机。

**原机现状。** [原厂播放器](../reference/HiwonderSDK/hiwonder/ActionGroupControl.py)逐帧下发舵机目标，等待当前帧时长后检查停止标志。[起身示例](../reference/TonyPi/Functions/Fall_and_Stand.py)使用 IMU 估计倾角。项目的状态估计、动作仲裁和真机适配仍待实现。
