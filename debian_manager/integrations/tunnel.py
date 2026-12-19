"""Local tunnel readiness."""
from __future__ import annotations
from debian_manager.config.runtime import INSTALLED, SETTINGS

from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


from debian_manager.core.process import _version, _TIMEOUT
def tunnel_status() -> dict:
    if INSTALLED and not SETTINGS.integrations.tunnel:
        return {"status": "disabled", "ready": False, "available": False}
    ready, available = False, False
    try:
        request = Request("http://127.0.0.1:18765/readyz", headers={"User-Agent": "debian-server-manager/1"})
        with urlopen(request, timeout=_TIMEOUT) as response:
            body = response.read(1024).strip()
            ready = response.status == 200 and (
                body == b"ready" or body.startswith(b"ready (") and body.endswith(b")")
            )
        available = True
    except HTTPError:
        available = True
    except (OSError, URLError):
        pass
    result = {"available": available, "ready": ready}
    if Path("/opt/debian-server-manager/tunnel-client").exists():
        result["version"] = _version("/opt/debian-server-manager/tunnel-client")
    return result
