"""Bounded hostnames for external queries."""
import re

_HOSTNAME = re.compile(r"(?=.{1,253}\.?$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.?")


def valid_host(host: str) -> bool:
    return bool(_HOSTNAME.fullmatch(host))
