"""Manual world-frame positions for display. No camera-derived target acquisition."""
import json
import math
from pathlib import Path

FIELD_MM = 1000


def load_poses(path):
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    poses = {}
    for key in ("self", "peer"):
        pose = data.get(key)
        if pose is None:
            poses[key] = None
            continue
        values = [pose[k] for k in ("x_mm", "y_mm", "yaw_deg")]
        if not all(type(v) in (float, int) and math.isfinite(v) for v in values):
            raise ValueError("pose coordinates must be finite numbers")
        poses[key] = dict(zip(("x_mm", "y_mm", "yaw_deg"), values))
        poses[key]["posture"] = str(pose.get("posture", "unknown"))[:32]
    return poses


def relative_xy(poses):
    a, b = poses.get("self"), poses.get("peer")
    if not a or not b:
        return None
    dx, dy = b["x_mm"]-a["x_mm"], b["y_mm"]-a["y_mm"]
    heading = math.radians(a["yaw_deg"])
    return (round(dx*math.cos(heading) + dy*math.sin(heading)),
            round(-dx*math.sin(heading) + dy*math.cos(heading)))


def window(snapshot, stop):
    import tkinter as tk
    root = tk.Tk()
    root.title("TonyPi · 场地监视")
    canvas = tk.Canvas(root, width=570, height=620, background="#f6f6f1", highlightthickness=0)
    canvas.pack()

    def draw():
        if stop.is_set():
            root.destroy()
            return
        status = snapshot()
        canvas.delete("all")
        canvas.create_rectangle(35, 35, 535, 535, fill="#fff", outline="#36444a", width=2)
        for i in range(1, 4):
            n = 35 + 125*i
            canvas.create_line(n, 35, n, 535, fill="#ddd")
            canvas.create_line(35, n, 535, n, fill="#ddd")
        poses = status.get("poses", {})
        for key, label, color in (("self", "己方", "#187477"), ("peer", "对方", "#a04b38")):
            pose = poses.get(key)
            if pose:
                x = 35 + pose["x_mm"]*.5
                y = 535 - pose["y_mm"]*.5
                rad = math.radians(pose["yaw_deg"])
                canvas.create_oval(x-7,y-7,x+7,y+7,fill=color,outline=color)
                canvas.create_line(x,y,x+25*math.cos(rad),y-25*math.sin(rad),fill=color,
                                   width=3,arrow=tk.LAST)
                canvas.create_text(x,y+20,text=label+" · "+pose["posture"],fill=color)
        rel = relative_xy(poses)
        caption = "相对坐标未知" if rel is None else f"相对己方：前 {rel[0]} mm，左 {rel[1]} mm"
        canvas.create_text(35,553,anchor="w",text=caption)
        canvas.create_text(35,577,anchor="w",text=status.get("summary","等待遥测"))
        canvas.create_text(35,600,anchor="w",text=status.get("pose_status","位置来源：未提供"))
        root.after(100, draw)
    root.protocol("WM_DELETE_WINDOW", stop.set)
    draw()
    root.mainloop()
