# 双端通信 v1

启动方法见[首版运行手册](../FIRST_RUN.md)。[机上服务](robot.py)使用持久 TCP、TCP_NODELAY 和逐行 UTF-8 JSON；[电脑端](client.py)测量 RTT 并校验回执。消息上限为 4096 字节。服务默认绑定 127.0.0.1:8765。

**当前状态：本机回环与分阶段回执已完成。** `python transport/loopback.py demo` 在一个命令中启动本机 TCP 服务和客户端，完成一次观测、请求、接受及完成回执。也可分别运行 `python transport/loopback.py server` 和 `python transport/loopback.py client`。仅监听 `127.0.0.1`，默认端口 8765。运行 `python -m unittest discover -s transport -p 'test_*.py'` 检查去重、过期和旧会话行为。服务端在执行动作前立即发送 `accepted`；断线重连创建新会话，使旧帧与旧请求失效。真机持续观测流、并发动作调度和局域网延迟仍待联调。

`robot_adapter.py` 提供 TonyPi 动作组执行适配器：由现场队员显式配置高层意图到已有 `.d6a` 文件的映射，再作为 `RobotEndpoint(executor=TonyPiActions(...))` 注入。模块在 Windows 上可导入；只有在机器人上实例化时才加载原厂 SDK。`hold` 当前仅表示不启动新动作，不是舵机急停。机器人观测上报仍需将摄像头、IMU 和目标检测结果接入 `RobotEndpoint.observe()`；没有可靠实测值时应保持 `unknown`。

`TonyPiSensors` 已封装原厂 `Camera.read()` 和 `Board.get_imu()` 的读取，并提供可注入的 `target_detector(image)`。IMU 姿态角沿用原厂起身示例的轴与阈值；仅给出前倒、后倒或未知，不能单凭该角度宣布站稳。相机封装不提供硬件采集时间或逐帧编号，不能用读取时刻冒充真实采集时刻。目标检测器和相对位姿估计仍需结合赛场标识、标定与真机样本确定。

| 方向 | 消息 | 作用 |
|---|---|---|
| PC → Pi | `{"v":1,"type":"poll"}` | 拉取当前最新遥测 |
| Pi → PC | `observation` | 返回会话、序号 seq、机上单调时刻 capture_s、本体状态及传感器摘要 |
| PC → Pi | `request` | 携带原会话 session、已观测的 seq、连接内单调递增的整数 id 及 intent |
| Pi → PC | `ack` | 回显 session、seq、id 及 accepted 或 rejected，可带拒绝原因 |

机器人按自己的采样时钟校验 300 ms 有效期。每连接保留最近 64 个已返回的观测及 64 条请求回执，旧请求不重放。会话在重连时更新。电脑记录往返延迟；无需对齐两端的单调时钟。起身及失稳时，本地运控优先。回执只确认请求处理，物理执行效果通过后续遥测与现场观察验证。

两套入口使用不同消息字段：主分支 robot/client/harness 使用 seq/capture_s；回放与 live/loopback 使用 frame_id/capture_ms，不可直接混接。

新增动作服务 `python -m motion.onboard_daemon --sim` 默认端口 9090，与 `live.py --host 127.0.0.1 --port 9090` 使用 frame_id/capture_ms 协议。连接后立即发送机器人生成的 observation，动作终态或拒绝后再发送下一帧；默认模拟模式需要显式注入 IMU 样本才能就绪。真实硬件入口去掉 --sim 会控制舵机，须在现场确认控制权和扶护后使用，不与原有 robot.py 服务同时运行。当前观测不包含目标定位，不能据此声称完整视觉自主已完成。

动作服务按已校验的 .d6a 路径逐帧播放，使用同一板卡读取带接收时间的 IMU。取消、断线或传感器失效会停止后续帧；已经下发的当前帧仍可能完成。completed 仅确认命令序列播放完成，不代表机器人实际站稳。新增 balance_controller.py 保留为独立模块，未自动接管真机平衡。
