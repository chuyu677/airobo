"""Custom Rule 4.3.3 mandatory step-back + upright guard hold when opponent falls."""

KEYFRAMES = [
    ("stand", 1, 150),
    ("back_start", 2, 220),
    ("back_fast", 2, 240),
    ("back_fast", 4, 240),
    ("back_end", 2, 220),
    ("stand", 1, 400),
]

if __name__ == "__main__":
    from export_d6a import export_action

    export_action(__file__, KEYFRAMES)
