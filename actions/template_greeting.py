"""复制本文件到 actions/，改文件名和下面的动作分镜。"""

# 每一行是（原厂动作名，原厂关键帧编号，到达该姿态的毫秒数）。
# 连写两次相同姿态，第二行的时间就是停留时间。
KEYFRAMES = [
    ("stand", 1, 600),  # 站定
    ("wave", 2, 700),   # 举手
    ("wave", 2, 450),   # 停一下，让人看清手势
    ("stand", 1, 800),  # 放下手，回到站姿
]

if __name__ == "__main__":
    from export_d6a import export_action

    export_action(__file__, KEYFRAMES)
