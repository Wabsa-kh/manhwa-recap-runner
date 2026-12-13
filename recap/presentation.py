"""Video packaging kept separate from source-based story beats."""
import re


ENDING = {
    "next": "That’s where we’ll leave this part. Thanks for watching. If you’re enjoying the story, subscribe so you can find the next part when it’s ready. We’ll pick up right where we left off.",
    "final": "That brings this recap to a close. Thanks for sticking with the story all the way through. If you enjoyed watching it with me, subscribe for more recaps. I hope to see you in the next one.",
}


def ending_line(mode, custom=None):
    if mode == "off":
        return ""
    if mode not in ENDING:
        raise ValueError("Unknown video ending.")
    if custom:
        line = re.sub(r"\s+", " ", custom).strip()
        if not 12 <= len(line.split()) <= 90:
            raise ValueError("Use 12 to 90 spoken words for the custom closing message.")
        return line
    return ENDING[mode]
