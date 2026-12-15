import re


def parse_srt(content: str) -> list[tuple[str, str]]:
    """SRT matnini [(vaqt, matn), ...] ga ajratadi."""
    content = content.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    entries = []
    for block in re.split(r"\n\s*\n", content.strip()):
        lines = block.split("\n")
        for i, line in enumerate(lines[:3]):
            if "-->" in line:
                entries.append((line.strip(), "\n".join(lines[i + 1:]).strip()))
                break
    return entries


def build_srt(entries: list[tuple[str, str]]) -> str:
    return "\n\n".join(f"{n}\n{t}\n{x}" for n, (t, x) in enumerate(entries, 1)) + "\n"
