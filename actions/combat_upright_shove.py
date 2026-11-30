"""Custom upright (Rule 4.3.7 >=180mm compliant) combat double-arm shove + CoG recovery."""

KEYFRAMES = [
    ("stand", 1, 200),
    ("lift_up", 1, 260),
    ("go_hand_up", 1, 220),
    ("go_hand_up", 1, 180),
    ("stand", 1, 350),
]

if __name__ == "__main__":
    from export_d6a import export_action

    export_action(__file__, KEYFRAMES)
