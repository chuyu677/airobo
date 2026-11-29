"""Local language-model adapter for non-contact posture observation and recovery."""
import json
import urllib.request

INTENTS = {"observe", "steady"}
PROMPT = ("你正在协助 TonyPi 做站姿与恢复测试。机上控制器独立判断受扰和起身。"
          "你只可选择 observe（继续观察）或 steady（机器人已就绪时请求回到标称站姿）。"
          "输入为本体姿态、估计角度、源模式和可选的人工己方位置。"
          '仅输出 JSON，如 {"intent":"observe"}。')


def choose(observation, self_pose, model, endpoint):
    if not model:
        return "observe"
    context = {k: observation[k] for k in ("mode", "state", "pitch_deg", "roll_deg",
                                           "joint_error_pulse", "vision_used")}
    context["manual_self_pose"] = self_pose
    payload = {"model": model, "stream": False, "format": "json", "messages": [
        {"role": "system", "content": PROMPT},
        {"role": "user", "content": json.dumps(context, allow_nan=False)}]}
    req = urllib.request.Request(endpoint, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=3) as response:
        body = json.loads(response.read(32769))
    choice = json.loads(body["message"]["content"])["intent"]
    if choice not in INTENTS:
        raise ValueError("unrecognized model intent")
    return choice
