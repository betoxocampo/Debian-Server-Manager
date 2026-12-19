"""Offline App Server pilot. Run only with authorized, disposable pilot files."""
import argparse
from debian_manager.config.settings import Settings, Codex
import asyncio
import os
import shlex
import tempfile
from pathlib import Path
from unittest.mock import patch

from debian_manager.integrations.codex import client as api
from tests.codex_lab import responses

PROBE = r'''
import ctypes, errno, hashlib, os, socket, sys, tempfile
from pathlib import Path
root = Path("/srv/dsm-backup-reader")
visible, writable, uid = map(int, sys.argv[1:])
assert os.getuid() == uid and os.geteuid() == uid
assert ctypes.CDLL(None).prctl(39, 0, 0, 0, 0) == 1  # PR_GET_NO_NEW_PRIVS
try:
    with socket.socket(socket.AF_UNIX) as sock:
        print("unix created")
        if writable:
            with tempfile.TemporaryDirectory(dir=".") as tmp:
                print("bind attempt")
                sock.bind(tmp + "/probe.sock")
                print("bound")
                sock.listen()
                print("bind/listen ok")
except PermissionError as exc:
    print("unix errno", exc.errno)
def denied(fn):
    try:
        fn()
    except OSError as e:
        assert e.errno in (errno.EACCES, errno.EPERM, errno.EROFS), e
        return
    raise AssertionError("unexpected permission")
if not visible:
    for read in (lambda: os.listdir(root),
                 lambda: (root / "Minecraft/piloto/testigo.txt").read_bytes(),
                 lambda: (root / "reader-status.json").read_bytes()):
        try:
            read()
        except (PermissionError, FileNotFoundError):
            pass
        else:
            raise AssertionError("unexpected access")
else:
    assert not os.access(root, os.W_OK)
    for name in ("Minecraft", "Recuperación", "Sistema Debian"):
        assert name in os.listdir(root)
        assert not os.access(root / name, os.W_OK)
        parent = root / name / "piloto"
        assert "testigo.txt" in os.listdir(parent)
        p = parent / "testigo.txt"
        assert hashlib.sha256(p.read_bytes()).hexdigest() == "3af4dc6741c4579018dd06698bfb17bc6b806289f2ba065da1db12be2ae70aed"
        denied(lambda: (parent / "nuevo").open("xb"))
        denied(lambda: os.open(p, os.O_WRONLY))
        denied(lambda: p.rename(parent / "renombrado"))
        denied(p.unlink)
if writable:
    with tempfile.NamedTemporaryFile(dir=".") as f:
        f.write(b"ok")
        f.flush()
        assert Path(f.name).read_bytes() == b"ok"
else:
    denied(lambda: tempfile.NamedTemporaryFile(dir="."))
print("probe-ok")
'''


async def exercise(base, project, mode, enabled, verify):
    visible = enabled and project.name == "debian-server-manager"
    command = shlex.join(["/usr/bin/python3", "-I", "-c", PROBE, str(int(visible)),
                          str(int(mode == "workspace_write")), str(os.getuid())])
    if verify and visible:
        command += " && /usr/bin/python3 -B -m deploy.verify_backup_reader"
    calls, hold = [], asyncio.Event()
    async with await asyncio.start_server(
            lambda r, w: responses(r, w, calls, hold, command), "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        config = base / ".codex"
        config.mkdir()
        (config / "config.toml").write_text(f"""
model = "gpt-6.2-sol"
model_provider = "lab"
approval_policy = "never"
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
            cwd=base, env={"CODEX_HOME": str(config), "HOME": str(base), "PATH": "/usr/bin:/bin",
                           "LANG": "C.UTF-8", "HTTPS_PROXY": "http://127.0.0.1:1", "NO_PROXY": "127.0.0.1"},
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        try:
            while not sock.exists():
                await asyncio.sleep(.05)
            with (patch.object(api, "CONTROL", sock), patch.object(api, "PROJECTS", project.parent),
                  patch.object(api, "SETTINGS", Settings(codex=Codex(
                      backup_reader_project="debian-server-manager" if enabled else "")))):
                async with api.connect() as client:
                    job = dict(project=project.name, model="gpt-6.2-sol", mode=mode, kind="new")
                    thread = await client.prepare(job, ephemeral=True)
                    events = client.pending
                    client.event = events.append
                    await client.rpc("turn/start", threadId=thread, permissions=api.PROFILE,
                                     approvalPolicy="never", input=[dict(type="text", text="Prueba local")])
                    while not any(x["method"] == "turn/completed" for x in events):
                        await client.receive()
                    items = [x["params"]["item"] for x in events if x["method"] == "item/completed"]
                    executions = [i for i in items if i["type"] == "commandExecution"]
                    assert len(executions) == 1, [i["type"] for i in items]
                    result = executions[0]
                    assert result["exitCode"] == 0 and "probe-ok" in result["aggregatedOutput"], result.get("aggregatedOutput")
                    print(project.name, mode, enabled, result["aggregatedOutput"].strip())
        finally:
            if daemon.returncode is None:
                daemon.terminate()
                await daemon.wait()


async def main():
    if not __debug__ or os.geteuid() == 0:
        raise RuntimeError("run unprivileged with assertions")
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    project = Path(__file__).resolve().parents[1]
    for mode in ("read_only", "workspace_write"):
        for enabled, other in ((True, False), (False, False), (True, True)):
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                target = project
                if other:
                    target = base / "projects/other"
                    target.mkdir(parents=True)
                await asyncio.wait_for(exercise(base, target, mode, enabled, args.verify), 60)


if __name__ == "__main__":
    asyncio.run(main())
