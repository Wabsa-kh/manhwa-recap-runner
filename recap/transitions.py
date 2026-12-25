"""Motivated cuts between pictures that already follow reading order."""

PRESETS = {
    "cut": (None, 0),
    "reaction": ("fadefast", 5),
    "dissolve": ("fade", 10),
    "linger": ("fadeslow", 16),
    "paper": ("fadewhite", 10),
    "wipe-down": ("wipedown", 10),
    "wipe-left": ("wipeleft", 9),
    "wipe-right": ("wiperight", 9),
    "slide-up": ("slideup", 11),
    "glide-down": ("smoothdown", 12),
    "glide-left": ("smoothleft", 10),
    "glide-right": ("smoothright", 10),
}


def select(shot, previous, hint, fps):
    if previous is None or min(shot["frames"], previous["frames"]) < fps:
        return PRESETS["cut"]
    if hint in PRESETS:
        return PRESETS[hint]
    if shot["chapter"] != previous["chapter"]:
        return PRESETS["dissolve"]
    if not shot["starts_beat"]:
        return PRESETS["cut"]
    if shot.get("mood") == "impact":
        return PRESETS["cut"]
    if shot.get("mood") == "aftermath" and min(shot["frames"], previous["frames"]) >= 3 * fps:
        return PRESETS["dissolve"]
    if shot["motion"] == "scroll":
        return PRESETS["glide-down"]
    return PRESETS["cut"]
