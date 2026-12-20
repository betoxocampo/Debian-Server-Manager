"""Signed source releases. Transport and signing identity are independent."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import tarfile
import time

VERSION = re.compile(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}")
MAX_BYTES = 16 * 1024 * 1024
SCHEMA = 1


def number(version):
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise ValueError("invalid release version")
    return tuple(map(int, version.split(".")))


def source_version(source):
    text = (source / "debian_manager/__init__.py").read_text()
    value = re.search(r'^__version__ = "([^"]+)"$', text, re.MULTILINE)
    if not value:
        raise ValueError("missing source version")
    number(value[1])
    return value[1]


REQUIRED = ("LICENSE", "dsm.py", "requirements.lock", "config/config.example.toml",
            "deploy/scripts/dsm", "deploy/scripts/dsm-admin", "debian_manager/__init__.py")


def permitted(name):
    if name in REQUIRED:
        return True
    path = PurePosixPath(name)
    if (str(path) != name or not path.parts or not re.fullmatch(r"[A-Za-z0-9_@./-]{1,200}", name)
            or any(x.startswith(".") or x in {"private", "__pycache__"} for x in path.parts)):
        return False
    if path.parts[0] == "debian_manager":
        return path.suffix == ".py" and all(part.isidentifier() for part in (*path.parts[:-1], path.stem))
    return (path.parent == PurePosixPath("deploy/systemd")
            and path.name.startswith(("debian-mcp.", "dsm-"))
            and not path.name.startswith(("dsm-backup", "dsm-mcp-ingress"))
            and path.suffix in {".service", ".timer", ".socket"})


def files(source):
    """Only runtime code and managed templates belong in an update."""
    for name in REQUIRED:
        path = source / name
        if path.resolve() != path.absolute() or not path.is_file():
            raise ValueError("missing or linked release input: " + name)
        yield name
    for folder in ("debian_manager", "deploy/systemd"):
        tree = source / folder
        if tree.resolve() != tree.absolute() or not tree.is_dir():
            raise ValueError("invalid release directory")
        for path in sorted(tree.rglob("*")):
            if path.is_symlink():
                raise ValueError("unexpected symbolic link")
            name = path.relative_to(source).as_posix()
            if path.is_file() and name not in REQUIRED and permitted(name):
                yield name


def unpack(archive, destination):
    seen = set()
    total = 0
    with tarfile.open(archive, mode="r:gz") as tar:
        for item in tar:
            total += item.size
            if (not item.isreg() or item.issparse() or not permitted(item.name) or item.name in seen
                    or total > MAX_BYTES or item.size < 0 or len(seen) >= 1000):
                raise ValueError("invalid source archive")
            seen.add(item.name)
            target = destination / item.name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as out, tar.extractfile(item) as src:
                out.write(src.read(item.size))
    if not set(REQUIRED).issubset(seen):
        raise ValueError("incomplete release")


def publish_source(source, destination, days=60):
    """Maintainer-side preparation only. Sign the resulting manifest separately."""
    if not 1 <= days <= 180:
        raise ValueError("invalid expiry")
    version = source_version(source)
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    archive = destination / "source.tar.gz"
    with tarfile.open(archive, "x:gz", format=tarfile.USTAR_FORMAT) as tar:
        for name in files(source):
            path = source / name
            info = tarfile.TarInfo(name)
            info.size = path.stat().st_size
            with path.open("rb") as stream:
                tar.addfile(info, stream)
    data = archive.read_bytes()
    manifest = dict(schema=SCHEMA, version=version, expires=int(time.time()) + days * 86400,
                    size=len(data), sha256=hashlib.sha256(data).hexdigest(),
                    platform="debian-13-amd64", python="3.13", config=1)
    (destination / "manifest.json").write_text(json.dumps(manifest, sort_keys=True) + "\n")


def fetch(url, limit):
    command = ["/usr/bin/curl", "-q", "--proto", "=https", "--proto-redir", "=https",
               "--max-redirs", "3", "--fail", "--silent", "--location", "--max-time", "60",
               "--max-filesize", str(limit), url]
    if os.geteuid() == 0:
        command = ["/usr/bin/setpriv", "--reuid=nobody", "--regid=nogroup",
                   "--clear-groups", "--no-new-privs", *command]
    result = subprocess.run(command, cwd="/", env={"PATH": "/usr/bin:/bin"}, capture_output=True,
                            stdin=subprocess.DEVNULL, timeout=65, check=True)
    if not 0 < len(result.stdout) <= limit:
        raise ValueError("invalid download size")
    return result.stdout


def keyring_status(keyring):
    """Check local prerequisites only. sqv authenticates the actual manifest."""
    try:
        info = keyring.lstat()
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unreadable"
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022 or not info.st_size:
        return "unsafe_or_empty"
    return "present"


def verify(directory, keyring):
    if keyring_status(keyring) != "present":
        raise ValueError("missing or unsafe local release keyring")
    subprocess.run(["/usr/bin/sqv", "--keyring", str(keyring), "--signature-file",
                    str(directory / "manifest.json.sig"), str(directory / "manifest.json")],
                   capture_output=True, timeout=10, check=True)


def latest(repository, directory, keyring, highest, *, check=False):
    if not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*", repository):
        raise ValueError("configure updates.repository and trust/release.pgp first")
    url = f"https://github.com/{repository}/releases/latest/download/"
    for name in ("manifest.json", "manifest.json.sig"):
        (directory / name).write_bytes(fetch(url + name, 16384))
    verify(directory, keyring)
    manifest = json.loads((directory / "manifest.json").read_bytes())
    if not isinstance(manifest, dict) or any(manifest.get(k) != v for k, v in
            dict(schema=SCHEMA, platform="debian-13-amd64", python="3.13", config=1).items()):
        raise ValueError("incompatible manifest")
    version = manifest.get("version")
    expiry = manifest.get("expires")
    size = manifest.get("size")
    if (type(expiry) is not int or not time.time() < expiry <= time.time() + 181 * 86400
            or type(size) is not int or not 0 < size <= MAX_BYTES
            or not re.fullmatch("[0-9a-f]{64}", str(manifest.get("sha256")))):
        raise ValueError("invalid or expired manifest")
    if number(version) < number(highest):
        raise ValueError("downgrade refused")
    if check or version == highest:
        return version
    data = fetch(url + "source.tar.gz", size)
    if len(data) != size or hashlib.sha256(data).hexdigest() != manifest["sha256"]:
        raise ValueError("source integrity check failed")
    archive = directory / "source.tar.gz"
    archive.write_bytes(data)
    unpack(archive, directory / "source")
    if source_version(directory / "source") != version:
        raise ValueError("source/manifest mismatch")
    return version
