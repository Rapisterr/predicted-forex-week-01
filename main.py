"""Sandbox entrypoint: copy PREDICTED.json to the output directory.

The grader mounts the repository at /bot and collects /output. Locally the
file sits beside this script. MAKEFUN_OUTPUT_DIR overrides the destination
for local checks. The copy is byte-identical on every run.
"""
import os
import shutil
from pathlib import Path


def source_path() -> Path:
    here = Path(__file__).resolve().parent
    for candidate in (here / "PREDICTED.json", Path("/bot/PREDICTED.json")):
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("PREDICTED.json not found beside main.py or in /bot")


def main() -> None:
    src = source_path()
    out_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    out_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, out_dir / "PREDICTED.json")


if __name__ == "__main__":
    main()
