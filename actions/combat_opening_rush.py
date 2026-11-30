"""Custom Rule 4.2 (#1) opening exit action: fast forward rush + stable stop (<5s for +30 pts)."""

KEYFRAMES = [
    ("stand", 1, 200),
    ("go_forward_start_fast", 3, 120),
    ("go_forward_start_fast", 6, 120),
    ("go_forward_start_fast", 9, 120),
    ("go_forward_fast", 3, 100),
    ("go_forward_fast", 6, 100),
    ("go_forward_fast", 10, 100),
    ("go_forward_end", 2, 160),
    ("stand", 1, 300),
]

if __name__ == "__main__":
    from export_d6a import export_action

    export_action(__file__, KEYFRAMES)
