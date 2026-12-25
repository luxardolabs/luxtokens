"""Refuse a D1001 build whose secrets.yaml is not filled in: a value still `placeholder`
(secrets.yaml.example's), or an ota_password under 16 characters (anyone on the display's network
could guess its way to a firmware upload), or with a second secrets.yaml under common/: ESPHome reads
the one beside the file that names a secret first, so the build would hold values this never saw. Reads the values as ESPHome does, with the YAML loader in
ESPHome's own image, so quotes, comments and CRLF line ends count as they do in the build.

Usage (the Makefile's check-secrets): python tooling/check_secrets.py [secrets.yaml]
"""

import sys
from pathlib import Path

import yaml

MIN_OTA_PASSWORD = 16


def main(path: str) -> int:
    try:
        with open(path) as f:
            secrets = yaml.safe_load(f) or {}
    except FileNotFoundError:
        print(f"REFUSING: no {path} (copy secrets.yaml.example and fill it)")
        return 1
    except (yaml.YAMLError, ValueError) as e:
        # Never the error itself: it quotes the value, which may be a password.
        mark = getattr(e, "problem_mark", None)
        where = f"{path}, line {mark.line + 1}" if mark else path
        print(f"REFUSING: {where} does not read as YAML: put the value in quotes")
        return 1
    nearer = sorted(str(p) for p in (Path(path).parent / "common").rglob("secrets.yaml"))
    if nearer:
        print(f"REFUSING: ESPHome would read {' '.join(nearer)} before {path}: keep one, at the root")
        return 1
    if not isinstance(secrets, dict):
        print(f"REFUSING: {path} is not a mapping of names to values")
        return 1
    placeholders = sorted(k for k, v in secrets.items() if str(v).strip() == "placeholder")
    if placeholders:
        print(f"REFUSING: {path} still holds a placeholder: {' '.join(placeholders)}")
        return 1
    if len(str(secrets.get("ota_password") or "")) < MIN_OTA_PASSWORD:
        print(f"REFUSING: ota_password is under {MIN_OTA_PASSWORD} characters")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "secrets.yaml"))
