"""Source and packaged launcher for the GUI and companion CLI."""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))


def _dispatch() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--cli":
        from twisted_mirror.cli import main as cli_main

        return cli_main(sys.argv[2:])

    from twisted_mirror.gui import main as gui_main

    return gui_main(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(_dispatch())
