"""Bootstrap from a reviewed local checkout or a root-owned release."""
from pathlib import Path
import sys

if __name__ == "__main__":
    if sys.version_info[:2] != (3, 13):
        raise SystemExit("DSM requiere Python 3.13")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from debian_manager.lifecycle.cli import main
    main()
