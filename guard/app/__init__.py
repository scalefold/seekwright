from pathlib import Path

_VERSION_PATH = Path(__file__).resolve().parent.parent / "VERSION"
VERSION = _VERSION_PATH.read_text(encoding="utf-8").strip()
