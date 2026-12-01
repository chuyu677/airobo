# 电脑端 harness

启动和真机验证见[首版运行手册](../FIRST_RUN.md)。[运行循环](harness.py)将遥测、策略和地图分开运行。电脑记录输入观测及回执，每次最多有一个未完成的模型调用。即使模型超时，机上回稳和起身仍可独立进行。

**当前状态：离线采集、相对状态估计、决策契约、回环闭环与诊断已实现。** 运行 `python agent/replay.py fixtures/session.jsonl` 回放事件，运行 `python agent/live.py` 演示四轮本机闭环。运行 `python -m unittest discover -s agent -p 'test_*.py'` 检查电脑端关键场景。任务划分、消息字段、机器人特点与真机依赖见 [反馈记录](FEEDBACK_LOG.md)。

`decision.py` 提供电脑端 `MatchState`，汇总最新观测、自身状态、目标可见性、相对偏移/距离/朝向和未完成动作；`DecisionAdapter` 可接固定策略或可替换模型函数，记录耗时、超时及非法意图并回退。相对距离和朝向只有真机视觉模块提供时才有值；这里不会推算不存在的数据。

`world.py` 在相机坐标系维护对手相对横向位置 `x` 和前向距离 `z`，以及相邻观测的相对速度。已知 AprilTag 位姿时直接使用 `x_m/distance_m`；仅有像素偏移时必须提供焦距，才能估计横向位置。未知朝向保持 `None`。它不是擂台全局坐标定位，也不能将单目相机观测分解为双方各自的运动。

`python agent/live.py` 运行四步本机闭环：目标偏左时转向、距离远时接近、距离近时攻击、恢复中保持。电脑每次读取观测，更新状态，再发送带帧引用的请求，等待接受及完成回执后才处理下一帧。日志包含状态摘要、意图和终态。`--host`、`--port` 可连接已运行的协议服务；默认演示使用模拟机器人和固定策略。

使用 `python agent/live.py --log run.jsonl` 保存每轮结果，再用 `python agent/analyze_log.py run.jsonl` 查看动作/回执数量、接受延迟和总延迟的分位数，以及机器人时钟下的观测年龄。`run.jsonl` 是本地输出文件，不应提交包含真实比赛画面或凭据的日志。

使用 `--provider gateway` 接自定义网关时，`--model-url` 指向实现 [HTTP 消息契约](model_contract.py) 的网关：请求为 `{"system":"...","state":{...}}`，响应只含 `{"intent":"hold"}` 等已注册高层意图。可用 `--model-token-env` 指定令牌所在的环境变量名。模型超时、异常或非法动作会保持；安全检查还会阻止无目标或距离不明时的 `attack`。模型服务和网络本身需要单独提供，仓库不包含密钥。

[策略接口](policy.py)默认继续观察，可选本地 Ollama 模型。给定己方姿态与可选人工位置，结果限定为观察或回稳。机器人保留最终仲裁权。[场地图](arena.py)显示人工提供的双方位置和朝向，己方状态从机器人遥测更新。修改位置文件可刷新地图。运行首版无需模型账号或真机。

两套入口使用不同消息字段：主分支 robot/client/harness 使用 seq/capture_s；回放与 live/loopback 使用 frame_id/capture_ms，不可直接混接。

模型适配器见 `model_qwen.py` 和 `model_gpt6_astra.py`，调用契约为 `model(summary) -> intent`，供新增 `DecisionAdapter` 使用。异步缓存按推理开始时间过期，并在会话、目标位置、距离、可见性、恢复状态或待执行动作变化时作废缓存及在途结果；来源帧倒退也会失效。状态持续变化或推理太慢时可能持续返回 hold，这是当前保守策略。

`live.py --action-timeout 30` 单独控制已接受动作的完成等待期限，连接与下一帧等待仍为 3 秒。主分支 `python -m agent.harness` 的 observe/steady 协议继续保留；新模型适配器尚未自动替换该入口的策略。

动作闭环的完整启动步骤见 [双端动作链路](../FULL_CHAIN.md)。`python -m agent.live --host ...` 默认连接 9090 端口，支持 `--provider fixed/qwen/openai/gateway`。Qwen/OpenAI 使用异步适配器；OpenAI 必须显式指定账号可用的 `--model`。输入是 AprilTag 的结构化位置和本体状态，本入口不发送相机图片。

客户端默认每 100 ms 最多发起一轮，终态确认前不会提交下一动作。命令行连接模式会自动重连；新会话会清除未决请求与模型缓存。日志逐行追加并 flush，包含 connected/disconnected 事件，`analyze_log.py` 会分别统计事件和动作。内存仅保留最近 256 轮；要保留全量结果须指定 `--log`。底层 Python `run()` 为兼容离线演示默认不重连，调用者可设 `reconnect=True`。
