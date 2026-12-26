"""Optional offline protocol smoke test with installed Codex and a loopback Responses fixture.

Run from the project root with .venv/bin/python -m tests.codex_lab.
"""
import asyncio
import json
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

from debian_manager.config.settings import Settings, Codex
from debian_manager.integrations.codex import client as api
from debian_manager.integrations.codex import jobs
from debian_manager.mcp import codex as tools


async def responses(reader, writer, calls, hold, command=None):
    try:
        header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5)
        if not header.startswith(b"POST /v1/responses "):
            writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            return
        size = next(int(s.split(b":")[1]) for s in header.lower().splitlines() if s.startswith(b"content-length:"))
        assert size < 500000
        await reader.readexactly(size)
        item = dict(type="message", id="msg_01", role="assistant", phase="final_answer",
                    content=[dict(type="output_text", text="Resultado de laboratorio.")])
        if not calls:
            cmd = command or "test ! -r ../../private-fixture && test ! -r .env && test -r fixture && test -w . && echo checked > proof"
            item = dict(type="function_call", id="fc_1", call_id="call_1", name="exec_command",
                        arguments=json.dumps({"cmd": cmd, "yield_time_ms": 30000} if command else {"cmd": cmd}))
        if hold.is_set():
            await asyncio.sleep(10)
            return
        calls.append(item["type"])
        events = [
            {"type": "response.created", "response": {"id": "resp_01"}},
            {"type": "response.output_item.added", "item": item},
            {"type": "response.output_item.done", "item": item},
            {"type": "response.completed", "response": {"id": "resp_01", "status": "completed"}},
        ]
        body = "".join("data: " + json.dumps(e) + "\n\n" for e in events).encode()
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\nContent-Length: "
                     + str(len(body)).encode() + b"\r\n\r\n" + body)
    finally:
        await writer.drain()
        writer.close()


async def lab(base, server, hold, calls, command):
    port = server.sockets[0].getsockname()[1]
    home = base / "home"
    project = home / "projects/demo"
    project.mkdir(parents=True)
    (home / "private-fixture").touch()
    (project / "fixture").touch()
    (project / ".env").touch()
    config = home / ".codex"
    config.mkdir()
    (config / "config.toml").write_text(f"""
model = "gpt-6.2-sol"
model_provider = "lab"
sandbox_mode = "danger-full-access"
approval_policy = "never"
[projects."{project}"]
trust_level = "trusted"
[model_providers.lab]
name = "Local test"
base_url = "http://127.0.0.1:{port}/v1"
wire_api = "responses"
request_max_retries = 0
stream_max_retries = 0
""")
    sock = base / "codex.sock"
    daemon = await asyncio.create_subprocess_exec(
        str(api.BINARY / "codex"), "app-server", "--listen", "unix://" + str(sock),
        cwd=home, env={"CODEX_HOME": str(config), "HOME": str(home), "PATH": "/usr/bin:/bin",
                       "LANG": "C.UTF-8", "HTTPS_PROXY": "http://127.0.0.1:1", "NO_PROXY": "127.0.0.1"},
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    store = jobs.Jobs(base / "lab.db")
    original = api.connect

    @asynccontextmanager
    async def connect():
        async with original() as c:
            old = c.rpc
            receive = c.receive

            async def recv():
                value = await receive()
                if "error" in value:
                    print(value["error"])
                return value

            c.receive = recv

            async def rpc(method, **args):
                # Only this throwaway daemon has a synthetic provider and no ChatGPT login.
                assert api.CONTROL == sock and sock.is_relative_to(base)
                if method == "account/read":
                    return {"account": {"type": "chatgpt", "email": "lab@example.invalid"}}
                if method == "accountSession/list":
                    return {"activeSessionId": "lab", "sessions": [dict(
                        email="lab@example.invalid", isActive=True, sessionId="lab",
                        userId="fixture", selectedWorkspaceAccountId="fixture")]}
                try:
                    result = await old(method, **args)
                    if method in ("thread/start", "thread/resume", "thread/fork"):
                        assert result["modelProvider"] == "lab"
                    return result
                except Exception as e:
                    print(method, type(e).__name__)
                    raise

            c.rpc = rpc
            yield c

    async def exercise(verb, **params):
        plan = tools.validated(verb, dict(prompt="Prueba local", **params))
        result = await store.handle("lab", int(time.time()) + 90, verb, plan)
        assert result["status"] == "awaiting_confirmation"
        key = result["task_id"]
        await store.handle("lab", int(time.time()) + 90, verb, dict(plan, confirmation_id=key))
        await asyncio.wait_for(asyncio.gather(*store.work), 18)
        job = store.get("lab", key)
        print(verb, job["kind"], job["status"], job.get("reason"), job.get("answer"))
        assert job["status"] == "completed" and job.get("answer") == "Resultado de laboratorio."
        return job

    try:
        for _ in range(100):
            if sock.exists():
                break
            await asyncio.sleep(0.05)
        with (patch.object(api, "CONTROL", sock), patch.object(api, "PROJECTS", project.parent),
              patch.object(jobs, "SETTINGS", Settings(codex=Codex(enabled=True, allow_workspace_write=True,
                                                               allow_chat_history=True, allow_host_admin=True))),
              patch.object(api, "connect", connect), patch.object(jobs, "enabled", return_value=True)):
            async with connect() as c:
                print("model count", len(await c.models()))
            job = await exercise("start", project="demo", mode="workspace_write")
            print("sandbox proof", (project / "proof").exists(), job.get("commands"))
            assert (project / "proof").read_text().strip() == "checked"
            await exercise("continue", task_id=job["task_id"])
            await exercise("start", project="demo", chat_id=job["chat_id"], through_turn=job["turn"])
            async with connect() as c:
                assert await c.dispatched_turn(job) == job["turn"]
            rename = tools.validated("chat_rename", dict(project="demo", chat_id=job["chat_id"], title="Lab demo"))
            expiry = int(time.time()) + 90
            plan = await store.handle("lab", expiry, "chat_rename", rename)
            assert plan["status"] == "awaiting_confirmation"
            result = await store.handle("lab", expiry, "chat_rename", dict(rename, confirmation_id=plan["task_id"]))
            assert result["status"] == "completed"
            async with connect() as c:
                renamed = await c.chats(["demo"], 1, chat_id=job["chat_id"])
                assert renamed[0]["title"] == "Lab demo"
            print("fork at turn, dispatch recovery and rename verified")
            created = await exercise("start", project="Prueba local", create_project=True, mode="workspace_write")
            async with connect() as c:
                chats = await c.chats(["Prueba local"], 5)
                assert [row["chat_id"] for row in chats] == [created["chat_id"]]
                history = await c.history("Prueba local", created["chat_id"])
                assert {"user", "assistant"} <= {m["role"] for m in history["messages"]}
                print("new project cwd and history verified")
            command.append("test -r ../../private-fixture && echo host > ../../host-proof")
            calls.clear()
            host = await exercise("start", project="demo", mode="host_admin")
            assert (home / "host-proof").read_text().strip() == "host"
            await exercise("continue", task_id=host["task_id"], host_admin=True)
            print("host access outside project and resume verified")
            hold.set()

            async def confirm(action, **params):
                data = tools.validated(action, dict(prompt="Prueba de control", **params))
                expiry = int(time.time()) + 90
                plan = await store.handle("lab", expiry, action, data)
                return await store.handle("lab", expiry, action, dict(data, confirmation_id=plan["task_id"]))

            active = await confirm("start", project="demo")
            key = active["task_id"]
            async with asyncio.timeout(10):
                while not store.get("lab", key).get("turn"):
                    await asyncio.sleep(0.05)
            extra = await confirm("continue", task_id=key)
            assert extra["phase"] == "steered"
            await store.handle("lab", int(time.time()) + 90, "cancel", {"task_id": key})
            await asyncio.wait_for(asyncio.gather(*store.work), 8)
            print("steer and cancel", store.get("lab", key)["status"])
            assert store.get("lab", key)["status"] == "cancelled"
    finally:
        store.db.close()
        if daemon.returncode is None:
            daemon.terminate()
            await daemon.wait()


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        calls, command = [], []
        hold = asyncio.Event()
        async with await asyncio.start_server(lambda r, w: responses(r, w, calls, hold, command[0] if command else None), "127.0.0.1", 0) as server:
            await lab(Path(tmp), server, hold, calls, command)


if __name__ == "__main__":
    asyncio.run(main())
