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

def editorial_fields(data):
    if not isinstance(data,dict):
        raise ValueError("Video messages must be a settings object.")
    fields = {}
    for key in ("intro","cta","credits"):
        text = str(data.get(key) or "").strip()
        if len(text)>360:
            raise ValueError("Intro, call to action and credits allow up to 360 characters each.")
        if text:
            fields[key] = text
    for key in ("previous_recap","include_outro","include_cta"):
        if key in data:
            fields[key] = bool(data[key])
    return fields


def release_messages(story):
    config = story.get("editorial")
    mode = story.get("ending","off")
    if config is None:
        return "",ending_line(mode,story.get("closing_message")),True
    reveal = story.get("previous_release_line")
    intro = [config.get("intro","")]
    if reveal and config.get("previous_recap",True):
        intro.append("Here’s where we left off. "+reveal)
    outro = []
    cta = config.get("include_cta",True)
    if mode != "off" and config.get("include_outro",True):
        custom = story.get("closing_message")
        if custom:
            outro.append(ending_line(mode,custom))
        elif mode=="next":
            outro.append("That’s where we’ll leave this part. Thanks for watching. We’ll pick up right where we left off next time.")
        else:
            outro.append("That brings this recap to a close. Thanks for sticking with the story all the way through. I hope to see you in the next one.")
    if mode != "off" and cta:
        outro.append(config.get("cta") or "If you enjoyed the story, subscribe for more recaps.")
    if mode != "off" and config.get("credits"):
        outro.append(config["credits"])
    return " ".join(filter(None,intro))," ".join(outro),cta
