"""Refresh the reviewed SHA-256 inventory before submitting a version."""
import json
from pathlib import Path
import sys

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from debian_manager.lifecycle.manager import source_hashes

(root / ".github/runtime.json").write_text(json.dumps(source_hashes(root), indent=2, sort_keys=True) + "\n")
