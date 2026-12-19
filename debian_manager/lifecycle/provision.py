"""Explicit installation assistants for new hosts. Never invoked by install or update."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

from .files import safe_dir
from .host import ENV, run, systemctl

PACKAGES = {"tailscale": "tailscale", "noip": "noip-duc", "onedrive": "rclone"}
PAPER = """[Unit]
Description=Paper Minecraft server
After=network.target

[Service]
User=minecraft
WorkingDirectory=/opt/minecraft/server
ExecStart=/usr/bin/java -jar /opt/minecraft/paper.jar --nogui
TimeoutStopSec=120
SuccessExitStatus=143
UMask=0027
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=/opt/minecraft/server
CapabilityBoundingSet=

[Install]
WantedBy=multi-user.target
"""


def stage_paper(jar, checksum, folder):
    if not re.fullmatch("[a-f0-9]{64}", checksum or ""):
        raise ValueError("supply a trusted --sha256 for the local Paper JAR")
    fd = os.open(jar, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as src:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 512 * 1024**2:
            raise ValueError("invalid jar")
        with (folder / "paper.jar").open("xb") as out:
            digest = hashlib.sha256()
            for block in iter(lambda: src.read(1024**2), b""):
                digest.update(block)
                out.write(block)
            if digest.hexdigest() != checksum:
                raise ValueError("Paper checksum mismatch")
    (folder / "paper.jar").chmod(0o644)


def provision(name, apply, jar=None, checksum=None):
    if name in PACKAGES:
        package = PACKAGES[name]
        if run("/usr/bin/dpkg-query", "-W", "-f=${db:Status-Status}", package,
               check=False).stdout == "installed":
            return "already installed; configure the existing integration"
        args = ["/usr/bin/apt-get", "--no-upgrade", "--no-remove", "install", "--", package]
        plan = run(args[0], "-s", *args[1:]).stdout
        if re.search(r"^(Remv|Purg) |^Inst \S+ \[", plan, re.MULTILINE):
            raise ValueError("review dependency upgrades separately")
        if not apply:
            return plan
        # APT retains its interactive consent prompt and its configured signed sources.
        subprocess.run(args, env=ENV, cwd="/", timeout=900, check=True)
        return "package installed; authenticate separately"
    root = Path("/opt/minecraft")
    unit = Path("/etc/systemd/system/minecraft.service")
    if (os.path.lexists(root) or os.path.lexists(unit) or os.path.lexists("/var/backups/minecraft") or
            systemctl("show", "minecraft.service", "-p", "LoadState", "--value",
                      check=False).stdout.strip() != "not-found"):
        raise ValueError("existing or unknown Paper installation; use adoption")
    if not apply:
        return "Prepare new Paper directory, service account and inactive unit. Supply Java and verified Paper JAR."
    if not jar or not Path("/usr/bin/java").is_file():
        raise ValueError("install a compatible Java runtime and provide --jar first")
    if run("/usr/bin/getent", "passwd", "minecraft", check=False).returncode != 2:
        raise ValueError("review existing Minecraft account")
    safe_dir(root.parent)
    safe_dir(unit.parent)
    with tempfile.TemporaryDirectory(dir=root.parent) as temp:
        folder = Path(temp)
        stage_paper(jar, checksum, folder)
        run("/usr/sbin/useradd", "--system", "--user-group", "--no-create-home", "--home-dir",
            str(root), "--shell", "/usr/sbin/nologin", "minecraft")
        root.mkdir(mode=0o755)
        (folder / "paper.jar").rename(root / "paper.jar")
    (root / "server").mkdir(mode=0o750)
    shutil.chown(root / "server", user="minecraft", group="minecraft")
    (root / "server/paper.jar").symlink_to("../paper.jar")
    safe_dir(Path("/var/backups/minecraft"), 0o700)
    with unit.open("xb") as out:
        out.write(PAPER.encode())
    systemctl("daemon-reload")
    return "Paper staged and stopped. Review EULA, Java, networking, access policy and backups before starting."
