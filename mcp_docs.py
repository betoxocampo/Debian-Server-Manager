"""Build the public catalog from local SDK registrations only."""
import argparse
import asyncio
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent
if ROOT.is_relative_to("/opt/debian-server-manager/releases"):
    raise RuntimeError("Genera el catálogo desde el repositorio")

from debian_manager import __version__, server
from debian_manager.admin.policy import Operation, SCOPES
from debian_manager.security.oauth import OAuthConfig, READ_SCOPE

# Additional checks in mcp/administration.py and admin/broker.py, absent from meta.
DYNAMIC = {
    "admin_cancel_request": "service",
    "admin_recent_requests": "service",
    "admin_request_status": "solicitud",
}
HOST = {"codex_task_start", "codex_task_continue"}
CODEX_PLANS = HOST | {"codex_chat_rename"}
PRIVATE = re.compile(
    r"@|://|(?:^|\s)/|\\|\b(?:\d{1,3}\.){3}\d{1,3}\b|\b[\w-]+\.(?:local|internal|ts\.net)\b"
    r"|onedrive|bearer|token|password|secret|[a-z0-9_-]{35,}", re.I
)


async def registry():
    # Format-valid placeholders only. list_tools serializes metadata in memory.
    identity = OAuthConfig("https://fixture.us.auth0.com/",
                           "https://api.openai.com/v1/mcp/tunnel_fixture123",
                           "auth0|fixture123", "fixture12345")
    result = {}
    for mode in ("limited", "private", "oauth", "admin"):
        runtime = server.create_server(
            "oauth" if mode == "admin" else mode,
            identity if mode in ("oauth", "admin") else None, admin_enabled=mode == "admin",
        )
        tools = await runtime.list_tools()
        result[mode] = {t.name: t for t in tools}
        if len(result[mode]) != len(tools):
            raise ValueError("Registro duplicado")
    full = result["admin"]
    if not full or not (DYNAMIC.keys() | HOST) <= full.keys():
        raise ValueError("Revisar condiciones del broker")
    for mode, entries in result.items():
        for name, tool in entries.items():
            if (tool.input_schema != full[name].input_schema or tool.annotations != full[name].annotations
                    or tool.description != full[name].description or (mode == "oauth" and tool.meta != full[name].meta)):
                raise ValueError("Metadatos distintos entre modos")
    return result


def kind(schema):
    if "anyOf" in schema:
        return " | ".join(map(kind, schema["anyOf"]))
    value = schema["type"]
    if value == "array":
        return f'array<{kind(schema["items"])}>'
    if value not in ("string", "integer", "number", "boolean", "null"):
        raise ValueError("Tipo sin resolver")
    return value


def describe(tool, profiles):
    name = tool.name
    purpose = re.sub(r" \(p\. ej\.[^)]*\)", "", tool.description.strip().splitlines()[0])
    if not purpose or PRIVATE.search(purpose):
        raise ValueError("Revisar descripción antes de publicar")
    scheme, = tool.meta["securitySchemes"]
    scopes = scheme["scopes"]
    allowed = [[READ_SCOPE], *[[READ_SCOPE, scope] for scope in SCOPES.values()]]
    if scheme["type"] != "oauth2" or scopes not in allowed:
        raise ValueError("Scopes sin resolver")
    schema = tool.input_schema
    properties = schema["properties"]
    required = set(schema.get("required", []))
    if schema["type"] != "object" or not required <= properties.keys():
        raise ValueError("Esquema sin resolver")
    params = [{"name": key, "type": kind(value), "required": key in required}
              for key, value in sorted(properties.items())]
    hints = tool.annotations
    mode = {(True, False): "lectura", (False, False): "escritura",
            (False, True): "administrativa crítica"}[hints.read_only_hint, hints.destructive_hint]
    plan = "confirmation_id" in properties
    if plan != hints.destructive_hint or "confirmation_id" in required:
        raise ValueError("Revisar confirmación")
    extra = []
    console = []
    if name in DYNAMIC:
        extra.append("scope del servicio según " + DYNAMIC[name])
    if name in HOST:
        extra.append("host_admin exige todos los scopes administrativos y habilitación local")
        console.append("host_admin")
    elif plan and name not in CODEX_PLANS:
        service, = [key for key, scope in SCOPES.items() if scope in scopes]
        for action in sorted(properties["action"]["enum"]):
            operation = Operation(service, action, {})
            if not operation.critical:
                raise ValueError("Acción crítica sin resolver")
            if operation.console_approval:
                console.append(action)
    return dict(name=name, purpose=purpose, profiles=profiles, parameters=params,
                read_only_hint=hints.read_only_hint, destructive_hint=hints.destructive_hint,
                inferred_mode=mode, oauth_scopes=scopes, runtime_conditions=extra,
                confirmation_id=plan, console_approval=console,
                example={key: "<sintético>" for key in sorted(required)})


def catalog():
    modes = asyncio.run(registry())
    tools = [describe(tool, [m for m in modes if name in modes[m]])
             for name, tool in sorted(modes["admin"].items())]
    return dict(repository_version=__version__, service_scopes=dict(sorted(SCOPES.items())), tools=tools)


def markdown(data):
    lines = ["# Catálogo MCP generado", "",
             f"Repositorio {data['repository_version']} · {len(data['tools'])} herramientas. "
             "La versión instalada y los permisos concedidos se desconocen.", "",
             "Actualiza con `.venv/bin/python -m mcp_docs`. Consulta también la [guía](TOOLS.md).", "",
             "## Cómo leer el catálogo", "",
             "El SDK proporciona el nombre, la primera línea del propósito, los tipos, los campos "
             "obligatorios, las anotaciones y los scopes OAuth declarados. "
             "La modalidad se deduce de read_only_hint y destructive_hint. "
             "Una lectura también puede exigir un scope administrativo. "
             "Los ejemplos son plantillas con marcadores sin validez operativa. "
             "La validación por acción puede exigir campos opcionales.", "",
             "Los perfiles reflejan registros del repositorio. limited y private carecen de metadatos OAuth. "
             "oauth es de lectura y admin añade administración OAuth del propietario. "
             "En ejecución influyen las integraciones habilitadas y las opciones de historial y escritura de Codex.", "",
             "Los requisitos adicionales resumen los controles de administración y del broker. "
             "El scope del servicio se obtiene de esta tabla.", "",
             "| Servicio | Scope adicional |", "| --- | --- |"]
    for service, scope in data["service_scopes"].items():
        lines.append(f"| {service} | `{scope}` |")
    lines += ["", "## Planes críticos", "",
              "Omite `confirmation_id` para solicitar el plan. Explica el impacto y espera aprobación "
              "explícita del propietario en otro turno. Repite los mismos argumentos con "
              "`confirmation_id` igual al `request_id` devuelto por los planes administrativos. "
              "Para `codex_chat_rename`, `codex_task_start` y `codex_task_continue`, usa el `confirmation_id` "
              "devuelto por la nueva vista previa (igual a su `task_id`); "
              "en una continuación no reutilices el ID del trabajo anterior. "
              "Si aparece `awaiting_console`, hace falta aprobación local. "
              "Ante una desconexión consulta el estado antes de reintentar.", ""]
    for t in data["tools"]:
        params = [f"`{p['name']}` ({'obligatorio' if p['required'] else 'opcional'}, `{p['type']}`)"
                  for p in t["parameters"]]
        lines += [f"## `{t['name']}`", "", t["purpose"], "",
                  "- Modalidad inferida · " + t["inferred_mode"],
                  "- Perfiles · " + ", ".join(t["profiles"]),
                  "- Scopes OAuth declarados · " + ", ".join(t["oauth_scopes"]),
                  "- Parámetros · " + (", ".join(params) or "ninguno")]
        lines.extend("- En ejecución · " + note for note in t["runtime_conditions"])
        if t["confirmation_id"]:
            source = ("el `confirmation_id` de la nueva vista previa (`task_id`)"
                      if t["name"] in CODEX_PLANS else "el `request_id` del plan")
            lines.append("- Plan y confirmación: usa como `confirmation_id` " + source)
        if t["console_approval"]:
            lines.append("- Aprobación en consola · " + ", ".join(t["console_approval"]))
        lines += ["- Ejemplo sintético · `" + json.dumps(t["example"], ensure_ascii=False) + "`", ""]
    return "\n".join(lines)


def generate(check, directory=ROOT / "docs"):
    data = catalog()
    outputs = {"MCP.md": markdown(data),
               "MCP.json": json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"}
    drift = False
    for name, content in outputs.items():
        path = directory / name
        if check:
            if not path.is_file() or path.read_bytes() != content.encode():
                print(f"{name} desactualizado. Ejecuta .venv/bin/python -m mcp_docs")
                drift = True
        else:
            path.write_bytes(content.encode())
    return int(drift)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    raise SystemExit(generate(parser.parse_args().check))
