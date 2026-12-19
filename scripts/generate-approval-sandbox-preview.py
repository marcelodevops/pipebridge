"""Emit the inert approval workflow for the dedicated hosted sandbox."""

from pipebridge.approvalpreview import WORKFLOW


if __name__ == "__main__":
    print(WORKFLOW.lstrip("\n"), end="")
