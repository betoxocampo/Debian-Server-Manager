"""Run the documented offline CLI suite from a disposable copy of its sources."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class RecoveryEvidenceKitTests(unittest.TestCase):
    def test_synthetic_cli_cases(self):
        source = Path(__file__).resolve().parent / "labs" / "minecraft-recovery"
        with tempfile.TemporaryDirectory() as work:
            for name in ("aceptar.py", "pruebas.py"):
                shutil.copyfile(source / name, Path(work) / name)
            result = subprocess.run(
                [sys.executable, "-IB", "pruebas.py"], cwd=work,
                capture_output=True, text=True, timeout=60,
            )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(sum(line.startswith("OK ") for line in result.stdout.splitlines()), 9)
