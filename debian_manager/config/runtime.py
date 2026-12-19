"""Only installed services consume host settings. Source checkouts are isolated."""
from pathlib import Path
from .settings import Settings, load

INSTALLED = Path(__file__).resolve().is_relative_to("/opt/debian-server-manager/releases")
SETTINGS = load() if INSTALLED else Settings()
