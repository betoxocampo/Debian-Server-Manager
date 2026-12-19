"""MCP tool schemas and a bounded client for the privilege-separated executor."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Annotated, Any, Literal

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.routes import build_resource_metadata_url
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field

from debian_manager.admin.policy import (
    BACKUP, BROKER_SOCKET, MAX_SUSPEND_MINUTES, MESSAGE_LIMIT, MIN_SUSPEND_MINUTES,
    PACKAGE, PLAYER, REQUEST_ID, SCOPES,
    DebianCriticalAction, EffectAction, Particle, Category, AUDIO_RANGES, MinecraftAction, MinecraftCriticalAction, NoipAction,
    ServiceCriticalAction, validate,
)
from debian_manager.security.oauth import READ_SCOPE, OAuthConfig

LOGGER = logging.getLogger(__name__)

WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)
EXTERNAL_WRITE = WRITE.model_copy(update={"open_world_hint": True})
CRITICAL = WRITE.model_copy(update={"destructive_hint": True})
EXTERNAL_CRITICAL = CRITICAL.model_copy(update={"open_world_hint": True})
READ_STATUS = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
Sound = Annotated[str, Field(max_length=512, pattern=r"^(?:[a-z0-9_.-]+:)?[a-z0-9_./-]+$")]
Distance = Annotated[float, Field(strict=True, ge=-30000000, le=30000000)]
Volume = Annotated[float, Field(strict=True, ge=0, le=AUDIO_RANGES["volume"][1])]
Pitch = Annotated[float, Field(strict=True, ge=0, le=2)]
Archive = Annotated[str, Field(pattern=BACKUP.pattern, max_length=80)]
Player = Annotated[str, Field(pattern=PLAYER.pattern, max_length=33)]
Package = Annotated[str, Field(pattern=PACKAGE.pattern, min_length=2, max_length=100)]
Message = Annotated[str, Field(max_length=200)]
RequestID = Annotated[str, Field(pattern=REQUEST_ID.pattern, min_length=24, max_length=24)]
RetryKey = Annotated[str, Field(pattern=REQUEST_ID.pattern, min_length=24, max_length=24,
    description="Genera una clave nueva de 24 caracteres alfanuméricos por intención. Reutilízala solo para reintentos idénticos de las últimas 24 h.")]
Confirmation = Annotated[str, Field(pattern=REQUEST_ID.pattern, min_length=24, max_length=24,
    description="Omite para previsualizar. Solo tras aprobación explícita del propietario usa el request_id con idénticos argumentos.")]
SuspendMinutes = Annotated[int, Field(
    strict=True, ge=MIN_SUSPEND_MINUTES, le=MAX_SUSPEND_MINUTES,
    description="Duración completa en minutos desde la suspensión. Obligatoria para action=suspend.",
)]


async def broker_call(request: dict) -> dict:
    async with asyncio.timeout(50):
        reader, writer = await asyncio.open_unix_connection(BROKER_SOCKET, limit=MESSAGE_LIMIT)
        try:
            writer.write(json.dumps(request, ensure_ascii=True).encode() + b"\n")
            await writer.drain()
            response = await reader.readline()
            result = json.loads(response)
            if not isinstance(result, dict):
                raise ValueError("unexpected_executor_response")
            return result
        finally:
            writer.close()
            await writer.wait_closed()


def challenge(config: OAuthConfig, scope: str) -> CallToolResult:
    metadata = build_resource_metadata_url(config.settings().resource_server_url)
    scopes = " ".join(dict.fromkeys((READ_SCOPE, scope)))
    return CallToolResult(
        is_error=True,
        structured_content={"status": "insufficient_scope", "required_scopes": scopes.split()},
        content=[TextContent(type="text", text=f"Autoriza el permiso {scope} y vuelve a intentar.")],
        meta={"mcp/www_authenticate": [
            f'Bearer resource_metadata="{metadata}", error="insufficient_scope", '
            f'error_description="Authorize the required service scope", scope="{scopes}"',
        ]},
    )


def payload(result: dict, *, error: bool = False) -> CallToolResult:
    return CallToolResult(
        is_error=error, structured_content=result,
        content=[TextContent(type="text", text=json.dumps(result, ensure_ascii=False))],
    )


def register(runtime, config: OAuthConfig) -> None:
    def metadata(service: str) -> dict:
        return {"securitySchemes": [{"type": "oauth2", "scopes": [READ_SCOPE, SCOPES[service]]}]}

    async def submit(service: str, verb: str, confirmation_id: str | None = None,
                     retry_key: str | None = None, **arguments: Any) -> CallToolResult:
        scope = SCOPES[service]
        verified = get_access_token()
        if not verified or verified.subject != config.owner_subject:
            LOGGER.warning("admin_call_denied service=%s reason=identity", service)
            return challenge(config, scope)
        if READ_SCOPE not in verified.scopes or scope not in verified.scopes:
            granted = sorted({READ_SCOPE, *SCOPES.values()} & set(verified.scopes))
            LOGGER.info("admin_call_denied service=%s reason=scope granted=%s", service, " ".join(granted))
            return challenge(config, scope)
        try:
            operation = validate(service, verb, {k: v for k, v in arguments.items() if v is not None})
        except ValueError as exc:
            return payload({"status": str(exc)}, error=True)
        try:
            result = await broker_call({
                "op": "critical" if operation.critical else "submit", "token": verified.token, "service": service,
                "action": verb, "arguments": operation.arguments, "confirmation_id": confirmation_id, "retry_key": retry_key,
            })
        except (OSError, TimeoutError, ValueError):
            return payload({"status": "executor_unavailable"}, error=True)
        if result.get("status") == "insufficient_scope":
            return challenge(config, scope)
        return payload(result, error=result.get("status") not in {"running", "completed", "awaiting_console", "awaiting_confirmation"})

    @runtime.tool(annotations=EXTERNAL_WRITE, meta=metadata("debian"))
    async def debian_admin(
        action: Literal["apt_refresh", "refresh_monitor", "resume_monitor"],
        monitor: Literal["host", "diagnostics"] | None = None,
    ) -> CallToolResult:
        """Actualiza índices sin instalar paquetes o recupera monitorización de Debian.

        apt_refresh omite monitor. refresh_monitor ejecuta el colector de host o diagnostics.
        resume_monitor inicia solo su temporizador habilitado e inactivo. Comprueba después con debian_health.
        """
        return await submit("debian", action, monitor=monitor)

    @runtime.tool(annotations=EXTERNAL_CRITICAL, meta=metadata("debian"))
    async def debian_admin_critical(
        action: DebianCriticalAction,
        packages: Annotated[list[Package], Field(min_length=1, max_length=8)] | None = None,
        duration_minutes: SuspendMinutes | None = None, confirmation_id: Confirmation | None = None,
    ) -> CallToolResult:
        """Actualiza paquetes, reinicia, apaga o suspende Debian con despertar automático.

        Usa suspend con duration_minutes para «suspende el servidor durante …».
        El equipo y el túnel quedan indisponibles hasta que se reanuden.
        """
        return await submit("debian", action, confirmation_id, packages=packages, duration_minutes=duration_minutes)

    @runtime.tool(annotations=READ_STATUS, meta=metadata("minecraft"))
    async def minecraft_access(player: Player) -> CallToolResult:
        """Comprueba por nombre exacto la lista de invitados y los vetos guardados de Paper.

        Conserva el prefijo de Floodgate. null indica que no hay evidencia suficiente. No garantiza el ingreso.
        """
        verified = get_access_token()
        if (not verified or verified.subject != config.owner_subject
                or not {READ_SCOPE, SCOPES["minecraft"]}.issubset(verified.scopes)):
            return challenge(config, SCOPES["minecraft"])
        try:
            result = await broker_call({"op": "minecraft_access", "token": verified.token, "player": player})
        except (OSError, TimeoutError, ValueError):
            return payload({"status": "executor_unavailable"}, error=True)
        return payload(result, error=result.get("status") not in {"ok", "partial"})

    @runtime.tool(annotations=EXTERNAL_WRITE, meta=metadata("minecraft"))
    async def minecraft_admin(
        action: MinecraftAction, player: Player | None = None, message: Message | None = None,
        reason: Message | None = None, name: Archive | None = None, retry_key: RetryKey | None = None,
    ) -> CallToolResult:
        """Inicia Paper, guarda el mundo en vivo, gestiona jugadores y anuncios.

        verify_backup comprueba una copia local. test_restore ensaya su extracción aislada sin detener Paper.
        Ambos exigen el nombre exacto en name. Consulta admin_request_status para el resultado."""
        return await submit("minecraft", action, player=player, message=message, reason=reason, name=name, retry_key=retry_key)

    @runtime.tool(annotations=EXTERNAL_WRITE, meta=metadata("minecraft"))
    async def minecraft_effect(
        action: EffectAction, player: Player, sound: Sound | None = None, particle: Particle | None = None,
        message: Message | None = None, retry_key: RetryKey | None = None,
        category: Category | None = None, volume: Volume | None = None, pitch: Pitch | None = None,
        left: Distance | None = None, up: Distance | None = None, forward: Distance | None = None,
    ) -> CallToolResult:
        """Envía un efecto a un único jugador conectado por nombre exacto, incluido el prefijo de Floodgate.

        sound requiere ID de minecraft_list_sounds o namespace:ruta. Por defecto player, volume 0.45, pitch 1.
        Bloques locales left/up/forward (0,1,0) desde los pies según la mirada. forward negativo detrás.
        stop_sound requiere ID y omitir category cubre todas. stop_all_sounds para todo o una categoría.
        particle requiere particle y whisper requiere message.
        prank da un susto de broma con siseo de creeper, corazones y remate en la barra de acción.
        Usa solo player y retry_key para prank. Máximo uno por jugador por minuto. Consulta el ID si se corta.
        """
        return await submit("minecraft", action, player=player, sound=sound, particle=particle,
                            category=category, volume=volume, pitch=pitch, left=left, up=up, forward=forward,
                            message=message, retry_key=retry_key)

    @runtime.tool(annotations=EXTERNAL_WRITE, meta=metadata("minecraft"))
    async def minecraft_title(
        action: Annotated[Literal["show", "clear", "reset"], Field(
            description="show muestra texto; clear borra títulos; reset borra títulos y restablece sus tiempos."
        )] = "show",
        text: Annotated[str | None, Field(max_length=256, description="Texto principal con acentos y emojis.")] = None,
        subtitle: Annotated[str | None, Field(max_length=256, description="Subtítulo opcional del título central.")] = None,
        color: Annotated[str, Field(description="Color de Minecraft en inglés o hexadecimal #RRGGBB.")] = "white",
        subtitle_color: Annotated[str, Field(description="Color independiente del subtítulo, en inglés o #RRGGBB.")] = "white",
        bold: bool = False,
        italic: bool = False,
        underlined: bool = False,
        strikethrough: bool = False,
        duration: Annotated[float, Field(ge=0, le=60, description="Segundos visibles del título central.")] = 5.0,
        fade_in: Annotated[float, Field(ge=0, le=60, description="Segundos de aparición.")] = 0.5,
        fade_out: Annotated[float, Field(ge=0, le=60, description="Segundos de desaparición.")] = 1.0,
        players: Annotated[list[Player] | None, Field(
            min_length=1, max_length=5, description="Hasta cinco nombres exactos de Java o Floodgate. Omite para todos."
        )] = None,
        retry_key: RetryKey | None = None,
        location: Annotated[Literal["title", "subtitle", "actionbar"], Field(
            description="Centro, subtítulo o barra de acción. La barra usa la duración nativa del cliente."
        )] = "title",
    ) -> CallToolResult:
        """Muestra o borra títulos de Minecraft para todos o jugadores concretos. Admite subtítulo, color y estilo.

        Para un título rojo en negrita de diez segundos usa action=show, text, color=red, bold=true,
        duration=10. Para borrar usa clear. Los tiempos de actionbar dependen del cliente.
        Los colores disponibles incluyen white, black, dark_blue, dark_green, dark_aqua, dark_red,
        dark_purple, gold, gray, dark_gray, blue, green, aqua, red, light_purple y yellow.
        """
        return await submit(
            "minecraft", "title", action=action, text=text, subtitle=subtitle, color=color,
            subtitle_color=subtitle_color, bold=bold, italic=italic, underlined=underlined,
            strikethrough=strikethrough, duration=duration, fade_in=fade_in, fade_out=fade_out,
            players=players, location=location, retry_key=retry_key,
        )

    @runtime.tool(annotations=EXTERNAL_CRITICAL, meta=metadata("minecraft"))
    async def minecraft_admin_critical(action: MinecraftCriticalAction, name: Archive | None = None,
                                       confirmation_id: Confirmation | None = None) -> CallToolResult:
        """Detiene o reinicia Paper, crea un respaldo o restaura un mundo. Restore exige nombre exacto y aprobación en consola."""
        return await submit("minecraft", action, confirmation_id, name=name)

    @runtime.tool(annotations=EXTERNAL_WRITE, meta=metadata("noip"))
    async def noip_admin(action: NoipAction) -> CallToolResult:
        """Actualiza el DNS ya configurado o inicia el cliente DUC."""
        return await submit("noip", action)

    @runtime.tool(annotations=EXTERNAL_CRITICAL, meta=metadata("noip"))
    async def noip_admin_critical(action: ServiceCriticalAction, confirmation_id: Confirmation | None = None) -> CallToolResult:
        """Detiene o reinicia el cliente DUC de No-IP."""
        return await submit("noip", action, confirmation_id)

    @runtime.tool(annotations=WRITE, meta=metadata("tailscale"))
    async def tailscale_admin(action: Literal["start"]) -> CallToolResult:
        """Inicia tailscaled."""
        return await submit("tailscale", action)

    @runtime.tool(annotations=CRITICAL, meta=metadata("tailscale"))
    async def tailscale_admin_critical(action: ServiceCriticalAction, confirmation_id: Confirmation | None = None) -> CallToolResult:
        """Detiene o reinicia tailscaled. Puede cortar la conexión de la tailnet."""
        return await submit("tailscale", action, confirmation_id)

    @runtime.tool(annotations=WRITE, meta=metadata("codex"))
    async def codex_admin(action: Literal["start"]) -> CallToolResult:
        """Inicia Codex Remote Control."""
        return await submit("codex", action)

    @runtime.tool(annotations=CRITICAL, meta=metadata("codex"))
    async def codex_admin_critical(action: ServiceCriticalAction, confirmation_id: Confirmation | None = None) -> CallToolResult:
        """Detiene o reinicia Codex Remote Control. Puede interrumpir sesiones activas."""
        return await submit("codex", action, confirmation_id)

    @runtime.tool(annotations=WRITE, meta={"securitySchemes": [{"type": "oauth2", "scopes": [READ_SCOPE]}]})
    async def admin_cancel_request(
        service: Literal["minecraft", "debian", "codex", "tailscale", "noip"], request_id: RequestID,
    ) -> CallToolResult:
        """Cancela solo un plan pendiente. No detiene trabajos iniciados. Requiere el permiso del servicio."""
        verified = get_access_token()
        if (not verified or verified.subject != config.owner_subject
                or not {READ_SCOPE, SCOPES[service]}.issubset(verified.scopes)):
            return challenge(config, SCOPES[service])
        try:
            result = await broker_call({"op": "cancel", "token": verified.token, "service": service,
                                        "request_id": request_id})
        except (OSError, TimeoutError, ValueError):
            return payload({"status": "executor_unavailable"}, error=True)
        return payload(result, error=result.get("cancelled") is not True)

    @runtime.tool(annotations=READ_STATUS, meta={"securitySchemes": [{"type": "oauth2", "scopes": [READ_SCOPE]}]})
    async def admin_recent_requests(
        service: Literal["minecraft", "debian", "codex", "tailscale", "noip"],
        limit: Annotated[int, Field(strict=True, ge=1, le=15)] = 5,
    ) -> CallToolResult:
        """Recupera IDs y fases de las últimas 24 h por servicio, con resultados inciertos primero.

        Úsala si se perdió una respuesta. Requiere también el permiso del servicio. Omite argumentos y resultados.
        """
        verified = get_access_token()
        if (not verified or verified.subject != config.owner_subject
                or not {READ_SCOPE, SCOPES[service]}.issubset(verified.scopes)):
            return challenge(config, SCOPES[service])
        try:
            result = await broker_call({"op": "recent", "token": verified.token, "service": service, "limit": limit})
        except (OSError, TimeoutError, ValueError):
            return payload({"status": "executor_unavailable"}, error=True)
        return payload(result, error=result.get("status") != "ok")

    @runtime.tool(annotations=READ_STATUS, meta={"securitySchemes": [{"type": "oauth2", "scopes": [READ_SCOPE]}]})
    async def admin_request_status(request_id: RequestID) -> CallToolResult:
        """Consulta una solicitud por ID. Requiere también el alcance administrativo del servicio de la solicitud."""
        verified = get_access_token()
        if not verified or verified.subject != config.owner_subject or READ_SCOPE not in verified.scopes:
            return challenge(config, READ_SCOPE)
        try:
            result = await broker_call({"op": "status", "token": verified.token, "request_id": request_id})
        except (OSError, TimeoutError, ValueError):
            return payload({"status": "executor_unavailable"}, error=True)
        return payload(result, error=result.get("status") not in {
            "running", "completed", "failed", "expired", "outcome_unknown", "reviewed", "cancelled",
            "awaiting_console", "awaiting_confirmation",
        })
