"""Entry point: `python -m companion` or `python companion/__main__.py`."""
import sys
from pathlib import Path

if not getattr(sys, "frozen", False):
    # Run from a source checkout: make `app` and `companion` importable.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from companion.app import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
