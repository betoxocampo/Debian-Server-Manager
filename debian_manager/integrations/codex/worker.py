"""systemd socket-activated bridge. Only root's verified broker can submit jobs."""

import asyncio
import json
import os
import re
import socket
import struct

from debian_manager.admin.policy import MESSAGE_LIMIT
from debian_manager.integrations.codex.client import Refused
from debian_manager.integrations.codex.jobs import Jobs
from debian_manager.mcp.codex import enabled, validated


async def serve(jobs, listener):
    active = 0

    async def connection(reader, writer):
        nonlocal active
        sock = writer.get_extra_info("socket")
        uid = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
        active += 1
        try:
            if uid != 0 or active > 8:
                return
            try:
                async with asyncio.timeout(22):
                    data = json.loads(await reader.readline())
                    if not enabled():
                        raise Refused("delegation_disabled")
                    if (not re.fullmatch("[0-9a-f]{64}", data["owner"]) or type(data["expires"]) is not int):
                        raise Refused("unauthorized")
                    args = validated(data["action"], data["arguments"])
                    reply = await jobs.handle(data["owner"], data["expires"], data["action"], args)
                    line = json.dumps(reply, allow_nan=False).encode() + b"\n"
                    if len(line) > MESSAGE_LIMIT:
                        raise Refused("result_too_large")
            except Refused as exc:
                line = json.dumps({"status": str(exc)}).encode() + b"\n"
            except Exception:
                line = b'{"status":"codex_unavailable"}\n'
            writer.write(line)
            await asyncio.wait_for(writer.drain(), 2)
        except (OSError, TimeoutError):
            pass
        finally:
            active -= 1
            writer.close()

    jobs.restart()
    server = await asyncio.start_unix_server(connection, sock=listener, limit=MESSAGE_LIMIT)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    if os.geteuid() == 0 or os.getenv("LISTEN_PID") != str(os.getpid()) or os.getenv("LISTEN_FDS") != "1":
        raise SystemExit("Se esperaba una unidad de usuario con socket de systemd")
    with socket.socket(fileno=3) as inherited:
        asyncio.run(serve(Jobs(), inherited))
