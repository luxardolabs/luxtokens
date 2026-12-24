"""Print a part of a YAML file's C++ as it stands, for a test to compile: what is tested is the display's
own code, never a copy of it.

    python yaml_lambda.py block <file> <text>          the `lambda: |-` body holding <text>
    python yaml_lambda.py range <file> <from> <to>     the lines from <from>'s to the next <to>'s
    python yaml_lambda.py inline <file> <after> <text> the first one-line lambda holding <text> past <after>

Prints nothing when the text is not there, so a test of code that is gone fails on what it did.
"""

import re
import sys
import textwrap


def main(kind: str, path: str, *args: str) -> str:
    with open(path) as f:
        lines = f.read().split("\n")
    at = next((n for n, line in enumerate(lines) if args[0] in line), None)
    if at is None:
        return ""
    if kind == "range":
        end = next(n for n in range(at, len(lines)) if args[1] in lines[n])
        return textwrap.dedent("\n".join(lines[at : end + 1]))
    if kind == "inline":
        line = next(line for line in lines[at:] if "lambda: '" in line and args[1] in line)
        return line.split("lambda: '", 1)[1].rstrip().removesuffix("'")
    start = at
    while not re.match(r"\s*- lambda: \|-", lines[start]):
        start -= 1
    indent = len(lines[start + 1]) - len(lines[start + 1].lstrip())
    end = start + 1
    while end < len(lines) and (not lines[end].strip() or len(lines[end]) - len(lines[end].lstrip()) >= indent):
        end += 1
    return textwrap.dedent("\n".join(lines[start + 1 : end]))


if __name__ == "__main__":
    print(main(*sys.argv[1:]).replace("${devicename}", "luxtokens_d1001"))
