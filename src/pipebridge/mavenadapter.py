"""Code-owned generated Maven runtime, emitted only for eligible mappings."""
from pathlib import Path

SCRIPT_PATH = "scripts/pipebridge_maven.py"


def script_source() -> str:
    return Path(__file__).with_name("mavenruntime.py").read_text(encoding="utf-8")
