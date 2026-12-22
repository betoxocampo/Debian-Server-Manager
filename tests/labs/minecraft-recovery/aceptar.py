"""Aceptación documental de una generación. Sin red ni escrituras."""
import argparse
import hashlib
import json
import os
import re
import stat

MAX = 65536
ID = r"[a-zA-Z0-9_-]{1,64}"
SHA = r"[0-9a-f]{64}"


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def read_json(folder, name):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=folder), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError
        data = stream.read(MAX + 1)
    if len(data) > MAX:
        raise ValueError
    return json.loads(data.decode(), object_pairs_hook=unique)


def matches(pattern, value):
    return isinstance(value, str) and bool(re.fullmatch(pattern, value))


def inventory(rows):
    if not isinstance(rows, list) or not rows:
        return None
    result = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"id", "bytes", "sha256"}:
            return None
        key, size, digest = row["id"], row["bytes"], row["sha256"]
        if (not matches(ID, key) or key in result or type(size) is not int
                or size <= 0 or not matches(SHA, digest)):
            return None
        result[key] = (size, digest)
    return result


def check(folder, generation, offline, synthetic):
    errors = []
    documents = {}
    for name in ("alcance", "manifiesto", "destino", "lectura"):
        if name == "lectura" and not offline:
            continue
        try:
            doc = read_json(folder, name + ".json")
            if not isinstance(doc, dict):
                raise ValueError
        except (OSError, ValueError, RecursionError):
            errors.append(name + " ausente o inválido")
            continue
        if doc.get("generacion") != generation:
            errors.append("Generación distinta o ausente en " + name)
        documents[name] = doc

    scope = documents.get("alcance", {}).get("requeridos")
    manifest = inventory(documents.get("manifiesto", {}).get("objetos"))
    if (not isinstance(scope, list) or not scope
            or not all(matches(ID, k) for k in scope) or len(scope) != len(set(scope))):
        errors.append("Alcance inválido")
    elif not manifest or set(manifest) != set(scope):
        errors.append("Manifiesto incompleto, inválido o fuera de alcance")

    target = documents.get("destino", {})
    if any(target.get(k) is not True for k in ("sano", "independiente", "espacio_suficiente")):
        errors.append("Falta constancia de destino sano, independiente y con espacio")

    if offline:
        reading = documents.get("lectura", {})
        observed = inventory(reading.get("objetos"))
        if reading.get("origen") != "lectura_externa_completa":
            errors.append("Sin declaración de lectura externa completa")
        if synthetic and observed:
            samples = reading.get("muestras")
            if (not isinstance(samples, dict) or samples.keys() != observed.keys()
                    or not all(isinstance(v, str) and v.isascii() for v in samples.values())):
                errors.append("Muestras sintéticas inválidas")
            else:
                calculated = {k: (len(v), hashlib.sha256(v.encode()).hexdigest())
                              for k, v in samples.items()}
                if calculated != observed:
                    errors.append("Digest o tamaño de muestra incorrecto")
        if not observed or not manifest or observed.keys() != manifest.keys():
            errors.append("Inventarios ausentes o distintos")
        elif any(observed[k][0] != manifest[k][0] for k in manifest):
            errors.append("Tamaño distinto")
        elif observed != manifest:
            errors.append("Digest SHA-256 distinto")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("modo", choices=["preflight", "verificar"])
    parser.add_argument("carpeta")
    parser.add_argument("generacion")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--sintetico", action="store_true")
    args = parser.parse_args()
    if not matches(ID, args.generacion):
        errors = ["Identificador inválido"]
    else:
        try:
            folder = os.open(args.carpeta, os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                errors = check(folder, args.generacion, args.modo == "verificar", args.sintetico)
            finally:
                os.close(folder)
        except OSError:
            errors = ["Carpeta inaccesible"]
    state = "BLOQUEADO" if errors else "DOCUMENTOS COHERENTES"
    source = "SINTÉTICO" if args.sintetico else "SIN AUTENTICAR"
    limit = "Solo declaraciones. Sin comprobar bytes ni disco."
    if args.sintetico:
        limit = "Solo ensayo local. Sin comprobar el respaldo ni el disco."
    pending = "Recuperación NO demostrada. Requiere owner_console y destino sano independiente."
    report = dict(modo=args.modo, evidencia=source, estado=state, fallos=errors,
                  limite=limit, recuperacion_demostrada=False, pendiente=pending)
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(args.modo + " · " + source, state, *("- " + e for e in errors),
              limit, pending, sep="\n")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
