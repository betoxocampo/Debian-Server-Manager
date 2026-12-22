"""Miniaturas ficticias, sin acceso al servidor."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parent
samples = {"parte_A": "abc", "parte_B": "xyz"}
rows = [{"id": k, "bytes": len(v), "sha256": hashlib.sha256(v.encode()).hexdigest()}
        for k, v in samples.items()]


def run(label, change, expected, mode="verificar"):
    docs = dict(alcance=dict(requeridos=list(samples)),
                manifiesto=dict(objetos=rows),
                destino=dict(sano=True, independiente=True, espacio_suficiente=True),
                lectura=dict(origen="lectura_externa_completa", objetos=rows, muestras=samples))
    for doc in docs.values():
        doc["generacion"] = "demo_01"
    change(docs)
    with tempfile.TemporaryDirectory(dir=root) as folder:
        for key, doc in docs.items():
            (Path(folder) / (key + ".json")).write_text(json.dumps(doc))
        command = [sys.executable, "-IB", str(root / "aceptar.py"), mode,
                   folder, "demo_01", "--sintetico"]
        for fmt in ([], ["--json"]):
            proc = subprocess.run(command + fmt, capture_output=True, text=True)
            assert proc.returncode == int(bool(expected)), label
            assert not proc.stderr and "NO demostrada" in proc.stdout
            assert all(x not in proc.stdout for x in ("demo_01", "parte_A", "abc", folder, rows[0]["sha256"]))
            if fmt:
                result = json.loads(proc.stdout)
                assert result["recuperacion_demostrada"] is False
                assert result["evidencia"] == "SINTÉTICO"
                assert bool(result["fallos"]) == bool(expected)
                assert expected in " ".join(result["fallos"])
            elif not expected:
                print(proc.stdout)
        print("OK", label, "salida", proc.returncode)


run("preflight sin lectura", lambda d: d.pop("lectura"), "", "preflight")
run("éxito sintético", lambda d: None, "")
run("otra generación", lambda d: d["lectura"].update(generacion="demo_02"), "Generación distinta")
run("manifiesto incompleto", lambda d: d["manifiesto"].update(objetos=rows[:1]), "Manifiesto incompleto")
run("digest incorrecto", lambda d: d["manifiesto"].update(
    objetos=[dict(rows[0], sha256="0"*64), rows[1]]), "Digest SHA-256")
run("sin destino", lambda d: d.pop("destino"), "Falta constancia", "preflight")
run("destino no sano", lambda d: d["destino"].update(sano=False), "Falta constancia")
run("muestra alterada", lambda d: d["lectura"].update(muestras=dict(samples, parte_A="def")), "de muestra")
run("sin lectura", lambda d: d.pop("lectura"), "lectura ausente")
