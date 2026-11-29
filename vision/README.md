# 摄像头与视觉

**已有材料。** icSpring USB 摄像头在真机上通过 V4L2 输出 640×480 彩色画面。一次 YUYV 短测请求 30 FPS，实收约 12.5 FPS，帧间隔约 80 ms。原厂 MJPEG 服务使用 8080 端口，可重复发送最后一帧。网络包到达时间不能替代采集时间。

[相机标定](../reference/TonyPi/Functions/CameraCalibration/)、[NanoTrack 三个 ONNX 文件](../reference/TonyPi/Functions/model/nanotrack/)和[跟踪示例](../reference/TonyPi/Functions/track.py)都在仓库中。NanoTrack 需要初始框。双线程 CPU、合成输入下，跟踪计算中位数约 36 ms；YOLOv5n 在 320×320、PyTorch 双线程下前向约 307 ms。这些数值不含采集、显示和整条链路开销。

**开发内容。** 为图片序列、录像和后续 USB 输入设计统一的帧读取入口。先用可控场景验证边界可见、边界出画、输入重复和输入中断。每条观测携带帧编号、采集时间、图像尺寸和结果是否有效。距离估计先注明单位与标定依据。摄像头遮挡时应输出未知。

**离线验收。** [合成画面](../fixtures/vision/)是 160×120 的 PNG：第一张含一条竖直色带，第二张为空场景。它们用于读图、坐标和缺失结果测试。提交一条能处理本地图片目录或录像的命令、依赖说明、逐帧结果和耗时。现场准确率、实际帧率及曝光影响另列为真机验证项。
