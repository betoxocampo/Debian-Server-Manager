"""Paper administration through local service and RCON interfaces."""
from __future__ import annotations
from debian_manager.config.runtime import SETTINGS

import json
import os
import re
import socket
import stat
import struct
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


@dataclass(frozen=True)
class Config:
    server_dir: Path = Path(SETTINGS.minecraft.directory)
    backup_dir: Path = Path(SETTINGS.minecraft.backups)
    credential_file: Path = Path('/etc/debian-server-manager/minecraft-rcon-password')
    rcon_port: int = SETTINGS.minecraft.rcon_port
    service: str = SETTINGS.minecraft.service
    metadata_dir: Path = Path('/var/lib/debian-server-manager/backups')


DEFAULT = Config()
_NAME = re.compile(r'^(?:[A-Za-z0-9_]{1,16}|\.[A-Za-z0-9_]{1,32})$')

def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(args, text=True, capture_output=True, timeout=10, check=False)


def status(config: Config = DEFAULT) -> dict:
    try:
        result = _run('systemctl', 'show', config.service, '--property=LoadState,ActiveState,SubState,MainPID,Result,InvocationID,ExecMainStartTimestampMonotonic', '--no-pager')
        values = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
        return {'service': config.service, 'load_state': values.get('LoadState', 'unknown'),
                'active_state': values.get('ActiveState', 'unknown'), 'sub_state': values.get('SubState', 'unknown'),
                'main_pid': int(values['MainPID']) if values.get('MainPID') else None, 'server_dir_exists': config.server_dir.is_dir(),
                'invocation': values.get('InvocationID'), 'start': values.get('ExecMainStartTimestampMonotonic'),
                'result': values.get('Result'), 'error': 'systemctl_failed' if result.returncode else None}
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        return {'service': config.service, 'error': str(exc)}


def logs(lines: int = 100, config: Config = DEFAULT) -> dict:
    if not isinstance(lines, int) or isinstance(lines, bool) or not 1 <= lines <= 1000:
        raise ValueError('lines must be between 1 and 1000')
    from collections import deque
    path = config.server_dir / 'logs' / 'latest.log'
    try:
        with path.open('r', encoding='utf-8', errors='replace') as stream:
            return {'lines': list(deque(stream, maxlen=lines)), 'error': None}
    except OSError as exc:
        return {'lines': [], 'error': str(exc)}


def _rcon_guard() -> bool:
    """Check the kernel rule before sending an RCON credential on a wildcard listener."""
    try:
        result = _run('/usr/sbin/nft', '-j', 'list', 'table', 'inet', 'dsm_minecraft')
        rules = json.loads(result.stdout)['nftables'] if result.returncode == 0 else []
        tables = [entry['table'] for entry in rules if 'table' in entry]
        chains = [entry['chain'] for entry in rules if 'chain' in entry]
        filters = [entry['rule'] for entry in rules if 'rule' in entry]
        return (
            len(tables) == len(chains) == len(filters) == 1
            and tables[0]['family'] == 'inet'
            and tables[0]['name'] == 'dsm_minecraft'
            and chains[0]['name'] == filters[0]['chain'] == 'input'
            and chains[0]['type'] == 'filter'
            and chains[0]['hook'] == 'input'
            and filters[0]['expr'] == [
                {'match': {'op': '!=', 'left': {'meta': {'key': 'iifname'}}, 'right': 'lo'}},
                {'match': {'op': '==', 'left': {'payload': {'protocol': 'tcp', 'field': 'dport'}}, 'right': 25575}},
                {'drop': None},
            ]
        )
    except (OSError, KeyError, ValueError, TypeError, subprocess.SubprocessError):
        return False


def _credentials(config: Config) -> str:
    properties = {}
    with (config.server_dir / 'server.properties').open(encoding='utf-8') as stream:
        for line in stream:
            key, sep, value = line.strip().partition('=')
            if sep and key in ('server-ip', 'enable-rcon', 'rcon.port'):
                properties[key] = value.strip()
    if properties.get('enable-rcon', '').lower() != 'true':
        raise RuntimeError('RCON is disabled')
    if properties.get('rcon.port', '25575') != str(config.rcon_port):
        raise RuntimeError('RCON port does not match configuration')
    check = _run('/usr/bin/ss', '-H', '-ltn', f'sport = :{config.rcon_port}')
    listeners = [line.split() for line in check.stdout.splitlines()]
    if check.returncode or not listeners or any(len(row) < 4 for row in listeners):
        raise RuntimeError('cannot verify RCON listener binding')
    loopback = all(row[3].rsplit(':', 1)[0] in ('127.0.0.1', '[::1]', '::1') for row in listeners)
    guarded = not loopback and config.rcon_port == 25575 and _rcon_guard()
    if not loopback and not guarded:
        raise RuntimeError('RCON requires a loopback listener or the verified local firewall rule')
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(config.credential_file, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise RuntimeError('RCON credential must be an owner-only regular file owned by the current user')
        with os.fdopen(fd, encoding='utf-8') as stream:
            fd = -1
            password = stream.read(4097).strip()
        if not password or len(password) > 4096 or '\n' in password or '\r' in password:
            raise RuntimeError('invalid RCON credential')
        return password
    finally:
        if fd != -1:
            os.close(fd)


def _packet(sock: socket.socket, request_id: int, kind: int, text: str) -> None:
    body = struct.pack('<ii', request_id, kind) + text.encode('utf-8') + b'\0\0'
    sock.sendall(struct.pack('<i', len(body)) + body)


def _recv(sock: socket.socket):
    def read(n):
        data = b''
        while len(data) < n:
            part = sock.recv(n - len(data))
            if not part:
                raise RuntimeError('RCON connection closed')
            data += part
        return data
    size = struct.unpack('<i', read(4))[0]
    if size < 10 or size > 4 * 1024 * 1024:
        raise RuntimeError('invalid RCON packet size')
    body = read(size)
    if body[-2:] != b'\0\0':
        raise RuntimeError('invalid RCON packet')
    return (*struct.unpack('<ii', body[:8]), body[8:-2].decode('utf-8', 'replace'))


def rcon_command(command: str, config: Config = DEFAULT) -> dict:
    if not isinstance(command, str) or not command or len(command.encode()) > 4096 or any(c in command for c in '\r\n\0'):
        raise ValueError('invalid command')
    password = _credentials(config)
    with socket.create_connection(('127.0.0.1', config.rcon_port), timeout=10) as sock:
        _packet(sock, 1, 3, password)
        request_id, kind, _ = _recv(sock)
        if request_id != 1 or kind != 2:
            raise RuntimeError('RCON authentication failed')
        _packet(sock, 2, 2, command)
        request_id, kind, response = _recv(sock)
        if request_id != 2 or kind != 0:
            raise RuntimeError('invalid RCON response')
        return {'response': response}


def _player(value: str) -> str:
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise ValueError('invalid Minecraft player name')
    return value


def access(player: str, config: Config = DEFAULT) -> dict:
    """Read only membership for one exact name, without returning profiles or reasons."""
    from uuid import UUID

    key = _player(player).casefold()

    def contains(filename: str) -> bool | None:
        try:
            flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
            with os.fdopen(os.open(config.server_dir / filename, flags), "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    return None
                raw = stream.read(2_097_153)
            if len(raw) > 2_097_152:
                return None
            rows = json.loads(raw)
            if not isinstance(rows, list) or len(rows) > 10_000:
                return None
            matches = []
            for row in rows:
                if (not isinstance(row, dict) or not isinstance(row.get("name"), str)
                        or not isinstance(row.get("uuid"), str)):
                    return None
                UUID(row["uuid"])
                if _player(row["name"]).casefold() == key:
                    matches.append(row)
            if len(matches) > 1:
                return None
            if matches and filename == "banned-players.json":
                expiry = matches[0].get("expires")
                if expiry != "forever":
                    return datetime.strptime(expiry, "%Y-%m-%d %H:%M:%S %z") > datetime.now(timezone.utc)
            return bool(matches)
        except (OSError, TypeError, ValueError, RecursionError):
            return None

    invited = contains("whitelist.json")
    banned = contains("banned-players.json")
    return {"status": "partial" if None in (invited, banned) else "ok",
            "whitelisted": invited, "banned": banned,
            "sampled_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def whitelist(action: str, player: str, config: Config = DEFAULT) -> dict:
    if action not in ('add', 'remove'):
        raise ValueError('whitelist action must be add or remove')
    return rcon_command(f'whitelist {action} {_player(player)}', config)


def kick(player: str, reason: str = '', config: Config = DEFAULT) -> dict:
    return rcon_command(f'kick {_player(player)}' + (' ' + _message(reason) if reason else ''), config)


def ban(player: str, reason: str = '', config: Config = DEFAULT) -> dict:
    return rcon_command(f'ban {_player(player)}' + (' ' + _message(reason) if reason else ''), config)


def pardon(player: str, config: Config = DEFAULT) -> dict:
    return rcon_command(f'pardon {_player(player)}', config)


def _message(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 256 or any(c in value for c in '\r\n\0'):
        raise ValueError('invalid message')
    return value


def announce(message: str, config: Config = DEFAULT) -> dict:
    return rcon_command('say ' + _message(message), config)


def save(config: Config = DEFAULT) -> dict:
    return rcon_command('save-all flush', config)


def display_title(options: dict, config: Config = DEFAULT) -> dict:
    """Send only validated title components and require Paper's success response."""
    from debian_manager.admin.policy import validate_title

    options = validate_title(options)
    targets = options["players"] or ["@a"]
    action = options["action"]
    placement = options["location"]
    commands = []

    def component(text: str, color: str) -> str:
        # SNBT strings use backslash escaping for only the quote delimiter and backslash.
        def quote(value: str) -> str:
            return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'

        attributes = [f'text:{quote(text)}', f'color:{quote(color)}']
        for field in ("bold", "italic", "underlined", "strikethrough"):
            attributes.append(f'{field}:{str(options[field]).lower()}')
        return '{' + ','.join(attributes) + '}'

    for target in targets:
        # The name filter accepts the dot-prefixed names used by Floodgate.
        selector = target if target == "@a" else f'@a[name="{target}"]'
        if action == "clear" and placement == "actionbar":
            commands.append((target, "actionbar", f'title {selector} actionbar {{text:""}}'))
            continue
        if action != "show":
            commands.append((target, action, f"title {selector} {action}"))
            continue
        if placement != "actionbar":
            ticks = [str(round(options[field] * 20)) for field in ("fade_in", "duration", "fade_out")]
            commands.append((target, "times", f'title {selector} times {" ".join(ticks)}'))
        if placement == "title":
            subtitle = component(options["subtitle"] or "", options["subtitle_color"])
            commands.append((target, "subtitle", f"title {selector} subtitle {subtitle}"))
        if placement == "subtitle":
            content = component(options["text"], options["color"])
            commands.append((target, "subtitle", f"title {selector} subtitle {content}"))
            commands.append((target, "title", f'title {selector} title {{text:""}}'))
        else:
            content = component(options["text"], options["color"])
            commands.append((target, placement, f"title {selector} {placement} {content}"))

    prefixes = {
        "times": "Changed title display times for ",
        "subtitle": "Showing new subtitle for ",
        "title": "Showing new title for ",
        "actionbar": "Showing new actionbar title for ",
        "clear": "Cleared titles for ",
        "reset": "Reset title options for ",
    }
    responses = []
    rejected_targets = set()
    for target, command_type, command in commands:
        if target in rejected_targets:
            continue
        response = rcon_command(command, config)["response"]
        accepted = isinstance(response, str) and response.startswith(prefixes[command_type])
        responses.append({
            "target": target, "command": command_type, "accepted": accepted,
            "response": response[:500] if isinstance(response, str) else None,
        })
        if not accepted:
            rejected_targets.add(target)
    timings_applied = sum(item["command"] == "times" and item["accepted"] for item in responses)
    return {
        "status": "rejected" if rejected_targets else "ok",
        "action": action, "text": options["text"], "subtitle": options["subtitle"],
        "recipients": options["players"] if options["players"] is not None else "all",
        "format": {field: options[field] for field in (
            "color", "subtitle_color", "bold", "italic", "underlined", "strikethrough",
        )},
        "location": placement,
        "timing": {
            "duration_seconds": options["duration"], "fade_in_seconds": options["fade_in"],
            "fade_out_seconds": options["fade_out"],
            "applied": timings_applied == len(targets),
        },
        "responses": responses,
    }


PARTICLES = {"hearts": "heart", "sparkles": "happy_villager", "portal": "portal", "smoke": "smoke"}


def player_effect(action: str, options: dict, config: Config = DEFAULT, *,
                  progress: Callable = lambda phase, checkpoint=None: None) -> dict:
    from typing import get_args
    from decimal import Decimal
    from debian_manager.integrations.minecraft.sounds import identifier
    from debian_manager.admin.policy import EffectAction, validate
    from debian_manager.integrations.minecraft.parsers import PLAYER_LIST

    if action not in get_args(EffectAction):
        raise ValueError("invalid_effect")
    args = validate("minecraft", action, options).arguments
    player = args["player"]
    # Resolve exactly one online profile, even when the name starts with a Floodgate dot.
    response = rcon_command("list", config)["response"]
    match = PLAYER_LIST.fullmatch(re.sub(r"§.", "", response).strip())
    if not match:
        return {"status": "rejected", "reason": "occupancy_unknown"}
    names = [name.strip() for name in match[2].split(",") if name.strip()]
    if len(names) != int(match[1]) or len(names) > 100:
        return {"status": "rejected", "reason": "occupancy_unknown"}
    if names.count(player) != 1:
        return {"status": "rejected", "reason": "player_not_online"}
    target = f'@a[name="{player}",limit=1]'
    at = f"execute at {target} run "
    if action == "prank":
        return _prank(target, config, progress)
    if action == "sound":
        def number(key, default):
            # Brigadier reads plain decimal notation, never exponents.
            return format(Decimal(str(args.get(key, default))), "f")

        position = f"^{number('left', 0)} ^{number('up', 1)} ^{number('forward', 0)}"
        command = (at + f"playsound {identifier(args['sound'])} {args.get('category', 'player')} "
                   f"{target} {position} {number('volume', 0.45)} {number('pitch', 1)}")
        prefix = "Played sound "
    elif action in ("stop_sound", "stop_all_sounds"):
        command = f"stopsound {target}"
        if action == "stop_sound":
            command += f" {args.get('category', '*')} {identifier(args['sound'])}"
        elif "category" in args:
            command += " " + args["category"]
        prefix = "Stopped "
    elif action == "particle":
        kind = PARTICLES[args["particle"]]
        command = at + f"particle minecraft:{kind} ~ ~1.5 ~ 0.4 0.35 0.4 0.03 12 normal {target}"
        prefix = "Displaying particle "
    elif action == "whisper":
        text = json.dumps(args["message"], ensure_ascii=False)
        command = f'tellraw {target} {{text:{text},color:"aqua"}}'
        prefix = None
    else:
        raise ValueError("invalid_effect")
    response = rcon_command(command, config)["response"]
    if prefix is None and not response.strip():
        return {"status": "submitted_to_paper", "client_delivery": None}
    if not prefix or not response.startswith(prefix):
        return {"status": "rejected", "reason": "paper_did_not_confirm", "client_delivery": None}
    return {"status": "accepted_by_paper", "client_delivery": None}


def _prank(target: str, config: Config, progress: Callable) -> dict:
    # Relative coordinates follow the target, including a change of dimension between steps.
    at = f"execute at {target} run "
    steps = (
        ("hiss", at + f"playsound minecraft:entity.creeper.primed hostile {target} ^ ^1 ^-1.5 0.4 1",
         "Played sound "),
        ("hearts", at + f"particle minecraft:heart ^ ^1.4 ^1.5 0.35 0.25 0.35 0.02 10 normal {target}",
         "Displaying particle "),
        ("punchline", f'title {target} actionbar {{text:"¡PUM! Era un creeper de peluche ♥",color:"green",bold:true}}',
         "Showing new actionbar title for "),
    )
    confirmed = []
    for step, command, prefix in steps:
        progress(step, {"confirmed_steps": confirmed.copy()})
        try:
            response = rcon_command(command, config)["response"]
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            return {"status": "outcome_unknown", "error": "effect_interrupted", "step": step,
                    "confirmed_steps": confirmed, "client_delivery": None}
        if not response.startswith(prefix):
            return {"status": "rejected", "reason": "paper_did_not_confirm", "step": step,
                    "confirmed_steps": confirmed, "client_delivery": None}
        confirmed.append(step)
        if step == "hiss":
            time.sleep(0.85)
    return {"status": "accepted_by_paper", "confirmed_steps": confirmed, "client_delivery": None}
