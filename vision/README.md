# 摄像头与视觉

离线目标采集可运行 `python vision/acquire.py fixtures/vision --rgb-min 0,0,140 --rgb-max 100,100,255`。该示例只说明从图片到 `observation` JSONL 的流程；样例中的蓝色色带是边界素材，不能当作真实对手颜色。`target.py` 可按现场颜色阈值找目标，只有给出焦距和目标实际宽度时才估算距离。`apriltag_target.py` 使用原厂 AprilTag 库和仓库相机标定文件，可输出标签相对横向位置与前向距离；需先确认赛方是否贴码、标签 ID 与实际边长。两种方法都不能在没有现场数据时保证目标识别准确率。

**从这里复制：[从一张图中找边界色带](template_boundary.py)。** 在 `vision/` 下另存脚本，保留 `observe(image)` 入口。输入一张 Pillow 图片，输出是否看到边界以及中心横坐标（像素，原点在左上角）。可以从颜色条件、最小覆盖范围或遮挡时的判断入手。若调整返回字段，请在 PR 中给出一组示例。

模板使用仓库里的[两张示例图](../fixtures/vision/)。蓝带占第 20 至 27 列时，预期中心为 23.5；空场景的坐标为 `None`。蓝色仅用于本例，赛场边界颜色需现场标定。

**PR 交什么？** 提交自己的图片处理函数，说明“图片里有什么 → 预期输出什么”。可以直接引用现有示例图。维护者如需本地预览，可选择运行：

```sh
python -m pip install Pillow
python vision/template_boundary.py fixtures/vision/01-boundary.png
python vision/template_boundary.py fixtures/vision/02-empty.png
```

**原机现状。** icSpring USB 摄像头已验证能输出 640×480 彩色画面。一次 YUYV 短测请求 30 FPS，实收约 12.5 FPS。原厂 8080 视频服务可重复发送最后一帧。可参考[相机标定参数](../reference/TonyPi/Functions/CameraCalibration/)、[NanoTrack 模型](../reference/TonyPi/Functions/model/nanotrack/)和[跟踪示例](../reference/TonyPi/Functions/track.py)。双线程 CPU 合成输入下，NanoTrack 跟踪计算约 36 ms，YOLOv5n 320×320 前向约 307 ms（中位数）。现场效果、采集延迟和动作期间的性能留到真机验收。
