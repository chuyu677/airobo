# 电脑决策—通信—机器人执行

本链路使用 `agent.live` ↔ `motion.onboard_daemon`，默认端口 9090，字段为 `session/frame_id/capture_ms`。旧的 `agent.harness` ↔ `transport.robot`（8765、`seq/capture_s`、observe/steady）保留用于原有姿态验证，两套服务不能同时控制机器人板卡。

## 本机验收

所有命令在仓库根目录执行。第一个终端启动纯模拟机器人，不导入板卡 SDK、不打开摄像头：

```sh
python -m motion.onboard_daemon --sim --sim-target --host 127.0.0.1
```

第二个终端启动固定策略，运行 30 轮后退出：

```sh
python -m agent.live --host 127.0.0.1 --samples 30 --log local/full-chain.jsonl
python agent/analyze_log.py local/full-chain.jsonl
```

启动初期会因未达到 600 ms 稳定窗口而拒绝请求；随后合成目标距离 0.2 m，固定策略请求 attack，服务返回 accepted/completed。合成目标明确标记 `vision_status=synthetic`，不代表实物识别或物理动作成功。仅 `--sim` 而不带 `--sim-target` 时目标未知，固定策略保持 hold。

## 接入 AprilTag 真机观测

用户已选用 AprilTag，实际标签 ID、边长、标定参数仍待现场提供。复制 `vision/apriltag.example.json` 到 `local/apriltag.json`，填写：

| 字段 | 内容 |
|---|---|
| `camera` | OpenCV 摄像头设备编号 |
| `tag_id` | 对手标签的确切整数 ID，不默认识别所有标签 |
| `tag_size_m` | 标签方形边缘的实测边长，单位米 |
| `calibration_npz` | 包含 mtx_array 和可选 dist_array 的标定文件；相对路径以配置文件所在目录为基准 |
| `image_width/image_height` | 标定对应的图像分辨率；示例 640×480 必须现场核对 |

示例中的 null 故意使启动失败，避免误用未知标签参数。已有原厂标定快照只能作为待核对资料。采集使用原始 OpenCV 帧，不自动执行原厂 Camera 类的翻转；标定、图像方向和实际摄像头必须一致。非零畸变系数会先用于去畸变；分辨率不匹配会返回目标未知。

机器人需要已有的 Hiwonder SDK、NumPy、OpenCV 和 `hiwonder.apriltag`。确认现场扶护和控制权、停止其他板卡控制进程后，在机器人仓库根目录运行：

```sh
python3 -m motion.onboard_daemon --host 127.0.0.1 --vision-config local/apriltag.json
```

这条命令会控制舵机并允许自主起身，不能用作只读摄像头检查。电脑建立 SSH 隧道（主机名按现场网络调整）：

```sh
ssh -N -L 9090:127.0.0.1:9090 pi@raspberrypi.local
```

然后使用上面的 `agent.live` 命令。相机采集/检测独立于运动与网络线程。视觉数据超过 500 ms、检测失败或标签丢失后，目标变为未知；机器人在接受依赖目标的动作前再次检查最新视觉结果。时间戳是驱动返回帧的接收时间，不是相机曝光时间，摄像头内部缓冲延迟仍需实测。

## 模型决策

模型收到机上提取的目标偏移、距离和本体状态，不传输原始图像。固定策略适合先验收链路，再切换模型。密钥只放环境变量，不写入配置、日志或仓库。

```sh
python -m agent.live --host 127.0.0.1 --provider qwen --model YOUR_QWEN_MODEL --log local/qwen.jsonl
python -m agent.live --host 127.0.0.1 --provider openai --model YOUR_OPENAI_API_MODEL --log local/openai.jsonl
```

Qwen 默认读取 DASHSCOPE_API_KEY（兼容 VLM_API_KEY），OpenAI 默认读取 OPENAI_API_KEY；`--model-token-env` 可更换变量名。OpenAI 必须指定账号实际可用的 API 模型名；类名不保证同名模型可用。`--model-url` 可替换 API base URL。

已有自定义网关可使用 `--provider gateway --model-url URL`，沿用 model_contract.py 中的 `{system,state} -> {intent}` 协议。

HTTP 默认超时 3 秒，异步缓存默认从请求开始计时最多 1.5 秒有效，可用 `--model-timeout`、`--cache-age` 配置。机器人网络帧默认 200 ms 有效，机端上限 300 ms。模型慢回复、异常输出、目标/姿态变化、断线、提交运动动作时都会失效旧结果。持续变化或推理慢于有效期会保持 hold；应依据实测延迟调整方案，不能把旧决策重新标记为新结果。

## 异常行为与验证边界

- 客户端默认最多每 100 ms 一轮，等待动作终态后再决策；`--action-timeout` 默认 30 秒。超时/断线会记录事件、取消旧连接、重新连接并创建新会话，不自动重放旧动作。
- 日志逐行追加并 flush；内存仅保留最近 256 轮。`--samples` 是本次累计完成或拒绝的轮数，断线事件不计入。
- 倒地抢占为每个请求永久设置取消标志；accepted 在 interrupted 前入队。取消阻止后续动作帧，已经下发的当前帧仍可能完成。completed 仅确认命令播放，不确认实际站稳。
- 起身失败锁定 recovery_failed，现场处理后重启。新增 balance_controller.py 尚未自动启用，主动平衡和完整赛场边界识别不属于本次已验证能力。
- 默认仅指定的 AprilTag 作为目标。标签安装、遮挡、相机方向、测距精度、真实模型延迟及动作稳定性仍需现场验收。

运行完整回归：

```sh
python tools/check_full_chain.py
```

回归包含原有测试、模拟 CLI 双进程、真实本机 TCP/HTTP、倒地竞争、断线恢复、畸形消息隔离、520 轮历史容量检查，以及 AprilTag 位姿转换到两种模型协议再到动作分发。AprilTag 检测结果、HTTP 模型服务、执行器均为测试替身；这些结果不宣称真机或付费模型已经验收。


## 已验证的只读真机遥测（2026-12-02）

硬件入口使用 `motion.telemetry.RobotTelemetry`，针对本机已测得的 SDK 加速度单位 g、直立负 X，将输入转换为仲裁器的 m/s²、直立正 X；+Z 前倾方向保持不变。不改变模拟/仲裁器规范输入。角速度仍明确为 `gyro_raw_sdk`，未宣称去偏或绝对航向。

机端从仓库根目录运行（前台，Ctrl-C 会恢复原厂服务）：

```sh
bash tools/run_readonly.sh --camera-only
```

启动器检查串口所有者与摄像头占用，临时冻结原厂三个控制服务。只读模式拒绝所有动作请求，禁用自动起身；也不生成或播放动作文件。不要同时运行其他控制进程。退出后不保留后台 daemon。

电脑建立两个 SSH 转发：

```sh
ssh -N -L 9090:127.0.0.1:9090 -L 8081:127.0.0.1:8081 pi@raspberrypi.local
python -m agent.observe --samples 100 --log local/observations.jsonl
```

浏览器打开 `http://127.0.0.1:8081/` 可取得最新 JPEG，刷新即可更新；无帧或过期返回 503。这是 harness 的独立相机路径，不依赖原厂 8080 视频服务，也不是 MJPEG 动态流。`--camera-only` 与 AprilTag 配置互斥；需要目标检测时改用已填写的 `--vision-config`。

新增观测字段：`read_only`、`pitch_deg/roll_deg/tilt_deg`、`imu`、`joints`（1—16）、`head_pwm`、`battery_mv`、`servo_read_retries`。位置/电压/温度等数值带 `value/valid/age_ms`；缺失、过期置 null，禁止用 0 替代。位置反馈最多重试一次，健康数据分散轮询；位置/头部有效期 1 秒，健康 15 秒，电池 3 秒，IMU 500 ms。年龄均来自机端单调时间，不可与电脑时钟直接相减。

只有相机时，`camera` 包含帧号、尺寸、接收帧率、新鲜度、错误；`vision_status=detector_not_configured`，目标保持未知，不能据画面存在推断已识别对手。位置反馈是读回脉冲，头部 PWM 也不是额外编码器角度。

本轮记录 60 条真实观测，稳定后 ready；预热 2 秒后的 42 条中，16 路位置和 IMU 全部有效（含 13 号）；快照传回电脑并人工检查。观测往返中位数 22.84 ms、最大 102.96 ms（本轮 SSH 转发），相机约 7.54 FPS。动作请求实测返回 rejected/read_only。821 个历史静止样本适配后全部 stable。未做动态恢复、主动平衡或攻击验收；未测曝光到电脑的完整图像延迟。原始数据在 `local/harness-fixed-20261202/`，历史回放在 `local/harness-data-20261202/`。

对手测距仍需实际标签 ID、实测边长和标定核对；赛场定位、边界距离、绝对航向仍无实测来源。不要伪造这些字段。
