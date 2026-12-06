import os
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from urllib.parse import urlsplit


MULTICAST = IPv4Network("224.0.0.0/4")
LOCAL_CONTROL = IPv4Network("224.0.0.0/24")
LOOPBACK = IPv4Network("127.0.0.0/8")
SSM = IPv4Network("232.0.0.0/8")


def allowed(address, networks):
    return any(IPv4Address(address) in network for network in networks)


@dataclass(frozen=True)
class Settings:
    multicast_ip: str
    sap_groups: tuple
    sap_port: int
    sap_senders: tuple
    media_groups: tuple
    ttl: int
    max_sessions: int
    http_bind: str
    http_port: int
    http_clients: tuple
    public_url: str
    udpxy_bind: str
    udpxy_port: int
    stream_limit: int
    stream_timeout: int
    cache_file: Path
    cache_interval: int

    @classmethod
    def from_env(cls, env=None):
        if env is None:
            env = os.environ

        def value(key, default):
            return env.get(key, default).strip()

        def integer(key, default, low, high):
            try:
                number = int(value(key, str(default)))
                if low <= number <= high:
                    return number
            except ValueError:
                pass
            raise ValueError(f"{key}: expected an integer in {low}..{high}")

        def ipv4(key, default):
            try:
                return IPv4Address(value(key, default))
            except ValueError:
                raise ValueError(f"{key}: expected an IPv4 address") from None

        def networks(key, default):
            try:
                return tuple(IPv4Network(item.strip()) for item in value(key, default).split(","))
            except ValueError:
                raise ValueError(f"{key}: expected comma-separated IPv4 CIDRs") from None

        try:
            groups = tuple(dict.fromkeys(
                IPv4Address(item.strip())
                for item in value("SAP_GROUPS", "224.2.127.254").split(",")
            ))
        except ValueError:
            raise ValueError("SAP_GROUPS: expected comma-separated IPv4 groups") from None
        if len(groups) > 16 or any(group not in MULTICAST or group in SSM for group in groups):
            raise ValueError("SAP_GROUPS: expected up to 16 IPv4 ASM multicast groups")
        http_bind = ipv4("HTTP_BIND", "127.0.0.1")
        multicast_ip = ipv4("MULTICAST_IP", "0.0.0.0")
        if http_bind.is_multicast or multicast_ip.is_multicast:
            raise ValueError("HTTP_BIND and MULTICAST_IP require a local IPv4 or 0.0.0.0")
        http_port = integer("HTTP_PORT", 8080, 1024, 65535)
        default_host = "127.0.0.1" if http_bind.is_unspecified else str(http_bind)
        url = value("PUBLIC_BASE_URL", f"http://{default_host}:{http_port}").rstrip("/")
        try:
            parsed = urlsplit(url)
            valid_url = (parsed.scheme in {"http", "https"} and parsed.hostname
                         and not any((parsed.path, parsed.username is not None, parsed.password))
                         and (parsed.port is None or parsed.port > 0)
                         and not any(char in url for char in "?#\\")
                         and all(32 < ord(char) < 127 for char in url))
        except ValueError:
            valid_url = False
        if not valid_url:
            raise ValueError("PUBLIC_BASE_URL: expected an HTTP(S) origin with optional port")

        backend = ipv4("UDPXY_BIND", "127.0.0.1")
        if backend not in LOOPBACK:
            raise ValueError("UDPXY_BIND must be in 127.0.0.0/8")
        backend_port = integer("UDPXY_PORT", 4022, 1024, 65535)
        if http_port == backend_port and (http_bind == backend or http_bind.is_unspecified):
            raise ValueError("HTTP and udpxy listeners overlap")
        clients = networks("HTTP_ALLOWED_CIDRS", "127.0.0.0/8")
        if any(network.prefixlen == 0 for network in clients):
            raise ValueError("HTTP_ALLOWED_CIDRS must not allow the entire IPv4 Internet")
        media = networks("MEDIA_ALLOWED_CIDRS", "239.0.0.0/8,232.0.0.0/8")
        if any(not network.subnet_of(MULTICAST) for network in media):
            raise ValueError("MEDIA_ALLOWED_CIDRS must contain only IPv4 multicast ranges")
        cache_file = value("CACHE_FILE", "/data/catalog.json")
        if not cache_file:
            raise ValueError("CACHE_FILE cannot be empty")

        return cls(
            str(multicast_ip), tuple(map(str, groups)), integer("SAP_PORT", 9875, 1024, 65535),
            networks("SAP_SENDER_CIDRS", "0.0.0.0/0"), media,
            integer("SAP_TTL_SECONDS", 3600, 10, 86400),
            integer("MAX_SESSIONS", 512, 1, 2048), str(http_bind), http_port, clients,
            url, str(backend), backend_port, integer("MAX_STREAMS", 4, 1, 32),
            integer("STREAM_TIMEOUT_SECONDS", 8, 2, 120), Path(cache_file),
            integer("CACHE_INTERVAL_SECONDS", 5, 1, 300),
        )
