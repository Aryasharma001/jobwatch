"""Zero-install launcher: `python run.py` works from any directory (puts ./src on the import path)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from jobwatch.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
