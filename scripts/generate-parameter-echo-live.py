"""Generate the exact typed parameter echo acceptance workflow."""
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/parameter-echo-generated-live.yml"


def generate():
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run([sys.executable, "-m", "pipebridge", "convert",
                        "examples/parameter-echo-live/Jenkinsfile", "--enable-parameters",
                        "--output", str(Path(tmp) / "migration")],
                       cwd=ROOT, check=True, capture_output=True, text=True)
        return (Path(tmp) / "migration/workflow.yml").read_text()


if __name__ == "__main__":
    WORKFLOW.write_text(generate())
