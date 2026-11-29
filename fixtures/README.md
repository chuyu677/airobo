# 共享接口草案

本页的 session.jsonl 是早期接口设计样例。当前运行程序使用的消息和单位见[首版通信说明](../transport/README.md)；地图演示输入见 [arena.json](arena.json)。

[session.jsonl](session.jsonl) 是合成的成功用例，每行一个 JSON 对象。字段用于并行开发，变更时请同步更新示例及相关方向的说明。

| 消息 | 含义 |
|---|---|
| observation | 机器人上报本次会话的帧序号、机上单调时钟采集时间和本体状态。没有边界信息时填 `unknown`。 |
| request | 电脑发送请求编号、引用帧、该帧可接受的最大年龄及意图。本例的 `hold` 表示保持就绪姿态。 |
| ack | 机器人使用同一请求编号回报 `accepted`、`completed`、`rejected` 或 `interrupted`。拒绝和中断附 `reason`。 |

以 `session + id` 标识一次请求，`session + frame_id` 标识一次观测。机器人在自己的时钟上计算“收到请求时刻减去引用帧采集时刻”。本例中 20 ms 时可接受，若首次到达已是 201 ms，则应拒绝。新会话中旧引用失效；重复编号应返回已知结果。电脑和机器人各自的单调时钟不能直接相减。

[vision/](vision/) 中两张 PNG 按文件名排序。画面尺寸为 160×120 像素，坐标原点在左上角。`01-boundary.png` 的竖直色带占 x=20 至 27（含两端），`02-empty.png` 无色带。这是合成测试数据，可随仓库分发。
