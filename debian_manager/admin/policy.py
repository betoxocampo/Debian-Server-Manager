"""Validated, fixed operations shared by the broker and the MCP catalog."""

import hashlib
import json
import math
import re
import unicodedata
from dataclasses import dataclass
from typing import Literal, get_args

from debian_manager.integrations.minecraft.sounds import Category, RESOURCE

DebianCriticalAction = Literal["apt_upgrade", "reboot", "poweroff", "suspend"]
MIN_SUSPEND_MINUTES = 20
# Conservative cap for supported RTC alarms.
MAX_SUSPEND_MINUTES = 28 * 24 * 60 - 1
ServiceCriticalAction = Literal["stop", "restart"]
NoipAction = Literal["refresh", "start"]
MinecraftAction = Literal[
    "start", "save", "verify_backup", "test_restore",
    "whitelist_add", "whitelist_remove", "kick", "ban", "pardon", "announce",
]
EffectAction = Literal["sound", "stop_sound", "stop_all_sounds", "particle", "whisper", "prank"]
AUDIO_RANGES = {"volume": (0, 3.4028234663852886e38), "pitch": (0, 2),
                **{axis: (-30_000_000, 30_000_000) for axis in ("left", "up", "forward")}}
Particle = Literal["hearts", "sparkles", "smoke", "portal"]
MinecraftCriticalAction = Literal["stop", "restart", "backup", "restore"]

BROKER_SOCKET = "/run/debian-server-manager/admin.sock"
MESSAGE_LIMIT = 16_384

SCOPES = {
    service: f"admin:{service}" for service in ("debian", "minecraft", "noip", "tailscale", "codex")
}
REQUEST_ID = re.compile(r"[a-zA-Z0-9_-]{24}")
PLAYER = re.compile(r"(?:[A-Za-z0-9_]{1,16}|\.[A-Za-z0-9_]{1,32})")
PACKAGE = re.compile(r"[a-z0-9][a-z0-9+.-]*[a-z0-9](?::[a-z0-9][a-z0-9-]{0,23})?")
BACKUP = re.compile(r"minecraft-[0-9]{8}T[0-9]{6}Z-[a-f0-9]{8}\.tar\.gz")
TITLE_COLORS = {
    "black", "dark_blue", "dark_green", "dark_aqua", "dark_red", "dark_purple", "gold", "gray",
    "dark_gray", "blue", "green", "aqua", "red", "light_purple", "yellow", "white",
}
TITLE_FIELDS = {
    "action", "text", "subtitle", "color", "subtitle_color", "bold", "italic", "underlined",
    "strikethrough", "duration", "fade_in", "fade_out", "players", "location",
}


def validate_title(arguments: dict) -> dict:
    if arguments.keys() - TITLE_FIELDS:
        raise ValueError("invalid_title_arguments")
    result = {
        "action": "show", "text": None, "subtitle": None, "color": "white", "subtitle_color": "white",
        "bold": False, "italic": False, "underlined": False, "strikethrough": False,
        "duration": 5.0, "fade_in": 0.5, "fade_out": 1.0, "players": None, "location": "title",
    }
    result.update(arguments)
    if not isinstance(result["action"], str) or result["action"] not in {"show", "clear", "reset"}:
        raise ValueError("invalid_title_action")
    if not isinstance(result["location"], str) or result["location"] not in {"title", "subtitle", "actionbar"}:
        raise ValueError("invalid_title_location")
    for field in ("text", "subtitle"):
        value = result[field]
        if value is not None and (
            not isinstance(value, str) or not value.strip() or len(value) > 256
            or any(unicodedata.category(character) in {"Cc", "Cs"} for character in value)
            or len(value.encode("utf-8")) > 1024
        ):
            raise ValueError("invalid_title_text")
    if result["action"] == "show" and result["text"] is None:
        raise ValueError("title_text_required")
    if result["action"] != "show" and (result["text"] is not None or result["subtitle"] is not None):
        raise ValueError("title_text_not_allowed")
    if result["subtitle"] is not None and result["location"] != "title":
        raise ValueError("subtitle_requires_title")
    for field in ("color", "subtitle_color"):
        value = result[field]
        if not isinstance(value, str) or not (value in TITLE_COLORS or re.fullmatch(r"#[a-fA-F0-9]{6}", value)):
            raise ValueError("invalid_title_color")
    for field in ("bold", "italic", "underlined", "strikethrough"):
        if type(result[field]) is not bool:
            raise ValueError("invalid_title_format")
    for field in ("duration", "fade_in", "fade_out"):
        value = result[field]
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 60:
            raise ValueError("invalid_title_time")
        result[field] = round(value * 20) / 20
    players = result["players"]
    if players is not None and (
        not isinstance(players, list) or not 1 <= len(players) <= 5
        or any(not isinstance(player, str) or not PLAYER.fullmatch(player) for player in players)
        or len(set(players)) != len(players)
    ):
        raise ValueError("invalid_title_players")
    return result

OPERATIONS = {
    "debian": {
        "refresh_monitor": ("monitor",), "resume_monitor": ("monitor",),
        "apt_refresh": (), "apt_upgrade": ("packages",), "reboot": (), "poweroff": (),
        "suspend": ("duration_minutes",),
    },
    "minecraft": {
        "start": (), "stop": (), "restart": (), "save": (), "backup": (),
        "test_restore": ("name",), "verify_backup": ("name",), "restore": ("name",), "whitelist_add": ("player",), "whitelist_remove": ("player",),
        "kick": ("player", "reason"), "ban": ("player", "reason"), "pardon": ("player",),
        "prank": ("player",), "sound": ("player", "sound", "category", *AUDIO_RANGES),
        "stop_sound": ("player", "sound", "category"), "stop_all_sounds": ("player", "category"),
        "particle": ("player", "particle"), "whisper": ("player", "message"),
        "announce": ("message",), "title": tuple(TITLE_FIELDS),
    },
    "noip": {"refresh": (), "start": (), "stop": (), "restart": ()},
    "tailscale": {"start": (), "stop": (), "restart": ()},
    "codex": {"start": (), "stop": (), "restart": ()},
}


@dataclass(frozen=True)
class Operation:
    service: str
    action: str
    arguments: dict

    @property
    def scope(self) -> str:
        return SCOPES[self.service]

    @property
    def critical(self) -> bool:
        return (
            self.action in {"stop", "restart"}
            or (self.service == "debian" and self.action in {"reboot", "poweroff", "suspend", "apt_upgrade"})
            or (self.service == "minecraft" and self.action in {"backup", "restore"})
        )

    @property
    def console_approval(self) -> bool:
        return (self.service, self.action) in {
            ("minecraft", "restore"), ("debian", "poweroff"),
            ("debian", "apt_upgrade"), ("tailscale", "stop"),
        }

    @property
    def impact(self) -> str:
        return {
            "restore": "Sustituye los mundos actuales y guarda los anteriores en el host.",
            "backup": "Detiene Paper durante la copia local y lo vuelve a iniciar si estaba activo.",
            "poweroff": "Programa el apagado. Se necesita acceso independiente para encender el equipo.",
            "reboot": "Programa el reinicio. Se interrumpen todas las conexiones.",
            "suspend": "Suspende el equipo y el túnel hasta que despierte.",
            "apt_upgrade": "Actualiza paquetes instalados y puede afectar servicios o el arranque.",
            "stop": f"Detiene {self.service}. Puede cortar el acceso al servicio.",
            "restart": f"Reinicia {self.service}. Se pueden interrumpir conexiones.",
        }[self.action]

    @property
    def background(self) -> bool:
        return self.critical or self.action in {"refresh_monitor", "resume_monitor", "start", "apt_refresh", "verify_backup", "test_restore", "title", "prank"}


def owner_binding(config: dict) -> str:
    fields = ["issuer", "resource", "owner_subject", "auth0_client_id", "registration", "cimd_url"]
    record = [config.get(field, "manual" if field == "registration" else None) for field in fields]
    if any(not isinstance(value, str) or not value for value in record[:4]):
        raise ValueError("invalid_owner_binding")
    return hashlib.sha256(json.dumps(record, separators=(",", ":")).encode()).hexdigest()


def validate(service: str, action: str, arguments: dict) -> Operation:
    if not isinstance(service, str) or not isinstance(action, str) or not isinstance(arguments, dict):
        raise ValueError("invalid_operation")
    allowed = OPERATIONS.get(service, {}).get(action)
    if allowed is None or (arguments.keys() - set(allowed)):
        raise ValueError("invalid_operation")

    if service == "minecraft" and action == "title":
        return Operation(service, action, validate_title(arguments))

    result = {}
    for field in allowed:
        arg = arguments.get(field, "" if field == "reason" else None)
        if field in AUDIO_RANGES or field == "category":
            if field not in arguments:
                continue
            if field == "category":
                if arg not in get_args(Category):
                    raise ValueError("invalid_category")
            else:
                low, high = AUDIO_RANGES[field]
                if type(arg) not in (int, float) or not low <= arg <= high:
                    raise ValueError("invalid_" + field)
            result[field] = arg
            continue
        if field == "duration_minutes":
            if type(arg) is not int or not MIN_SUSPEND_MINUTES <= arg <= MAX_SUSPEND_MINUTES:
                raise ValueError("invalid_suspend_duration")
            result[field] = arg
            continue
        if field == "packages":
            if not isinstance(arg, list) or not 1 <= len(arg) <= 8 or any(
                not isinstance(item, str) or not 2 <= len(item) <= 100 or not PACKAGE.fullmatch(item)
                for item in arg
            ) or len(arg) != len(set(arg)):
                raise ValueError("invalid_packages")
            result[field] = arg
            continue
        if not isinstance(arg, str):
            raise ValueError("invalid_arguments")
        if field == "monitor" and arg not in {"host", "diagnostics"}:
            raise ValueError("invalid_monitor")
        if field == "sound" and (len(arg) > 512 or not RESOURCE.fullmatch(arg)):
            raise ValueError("invalid_sound")
        if field == "particle" and arg not in get_args(Particle):
            raise ValueError("invalid_effect")
        if field == "player" and not PLAYER.fullmatch(arg):
            raise ValueError("invalid_player")
        if field == "name" and not BACKUP.fullmatch(arg):
            raise ValueError("invalid_backup")
        if field in {"message", "reason"} and (
            len(arg) > 200 or (field == "message" and not arg.strip()) or (arg and not arg.isprintable())
        ):
            raise ValueError("invalid_message")
        result[field] = arg
    return Operation(service, action, result)
