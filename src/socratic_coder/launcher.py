"""One-click launcher for Socratic Coder Streamlit Web UI."""

from __future__ import annotations

import sys
from pathlib import Path


def main() -> None:
    """Launch Streamlit Web UI cleanly from package entrypoint or Start-Socratic.bat."""
    from streamlit.web import cli as stcli

    app_path = Path(__file__).resolve().parent / "adapters" / "app_streamlit.py"
    extra_args = sys.argv[1:]
    sys.argv = [
        "streamlit",
        "run",
        str(app_path),
        "--browser.gatherUsageStats",
        "false",
        *extra_args,
    ]
    raise SystemExit(stcli.main())


if __name__ == "__main__":
    main()
