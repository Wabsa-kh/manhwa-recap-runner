import re


def word_count(line):
    return len(re.findall(r"\b[\w]+(?:['’,-][\w]+)*\b", line))


def seconds_for_line(line, wpm=230):
    return max(.25, word_count(line) * 60 / wpm)
