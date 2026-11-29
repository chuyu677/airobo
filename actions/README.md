# 动作设计

**从这里复制：[举手致意脚本](template_greeting.py)。** 在 `actions/` 下另存为自己的名字，例如 `hello_twice.py`。修改 `KEYFRAMES` 就能编排一个动作。每行依次填参考动作名、该动作的关键帧编号和到达该姿态的时长（毫秒）。连续写两次相同姿态，可以表达停顿。

模板的分镜是「站定 600 ms → 举手 700 ms → 停留 450 ms → 放下手 800 ms」。四行合计 2550 ms。可以改变节奏、重复手势或换一个结束姿态。参考动作名见[79 个原厂动作](../reference/TonyPi/ActionGroups/)；其中挥手和鞠躬已在真机演示。动作数据库中的 `Servo1` 等列记录舵机目标值。

**PR 交什么？** 提交改名后的 Python 脚本，写一句“希望现场看到什么”，再指出最值得观察的一处，例如手举起后是否停得足够明显。只交脚本即可。

**拿到 PR 后怎么试？** 在仓库根目录执行下列命令，会用标准库生成 `local/actions/template_greeting.d6a`。换成投稿的脚本名即可生成对应动作；重复执行会更新本地生成文件。随后可检查文件，再安排真机播放。

```sh
python actions/template_greeting.py
python tools/check_offline.py --file local/actions/template_greeting.d6a
```
