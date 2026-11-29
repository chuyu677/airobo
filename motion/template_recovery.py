"""复制并改名。输入一次本体状态，返回给执行器的建议。"""


def decide(posture: str, stable_ms: int, recovering: bool) -> str:
    """posture 为 stable、unstable 或 unknown；stable_ms 为连续站稳时长。"""
    if posture != "stable":
        return "hold"  # 失稳或观测未知时，暂缓新的动作请求
    if recovering and stable_ms < 600:
        return "hold"  # 再等一会儿，避免姿态刚回正就切换动作
    return "ready"


if __name__ == "__main__":
    # 两个调用示例；600 ms 是本创意的候选值，待实机检验。
    print(decide(posture="stable", stable_ms=200, recovering=True))  # hold
    print(decide(posture="stable", stable_ms=700, recovering=True))  # ready
