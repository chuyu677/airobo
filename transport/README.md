# 双端通信 v1

启动方法见[首版运行手册](../FIRST_RUN.md)。[机上服务](robot.py)使用持久 TCP、TCP_NODELAY 和逐行 UTF-8 JSON；[电脑端](client.py)测量 RTT 并校验回执。消息上限为 4096 字节。服务默认绑定 127.0.0.1:8765。

| 方向 | 消息 | 作用 |
|---|---|---|
| PC → Pi | `{"v":1,"type":"poll"}` | 拉取当前最新遥测 |
| Pi → PC | `observation` | 返回会话、序号 seq、机上单调时刻 capture_s、本体状态及传感器摘要 |
| PC → Pi | `request` | 携带原会话 session、已观测的 seq、连接内单调递增的整数 id 及 intent |
| Pi → PC | `ack` | 回显 session、seq、id 及 accepted 或 rejected，可带拒绝原因 |

机器人按自己的采样时钟校验 300 ms 有效期。每连接保留最近 64 个已返回的观测及 64 条请求回执，旧请求不重放。会话在重连时更新。电脑记录往返延迟；无需对齐两端的单调时钟。起身及失稳时，本地运控优先。回执只确认请求处理，物理执行效果通过后续遥测与现场观察验证。
