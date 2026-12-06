import hashlib
import re
import zlib
from dataclasses import dataclass
from ipaddress import IPv4Address, ip_address

from .config import LOCAL_CONTROL, SSM


MAX_DATAGRAM = 16_384
MAX_SDP = 65_536
NTP_OFFSET = 2_208_988_800
MAX_MEDIA = 16


class Rejected(ValueError):
    """Unusable announcement with a stable diagnostic reason."""


@dataclass(frozen=True)
class Channel:
    name: str
    group: str
    port: int
    protocol: str
    source: str | None

    @property
    def udpxy_path(self):
        source = f"{self.source}@" if self.source else ""
        return f"/{self.protocol}/{source}{self.group}:{self.port}/"

    @property
    def id(self):
        return hashlib.sha256(self.udpxy_path.encode("ascii")).hexdigest()[:24]


@dataclass(frozen=True)
class Announcement:
    sender: str
    session: tuple
    version: int
    deletion: bool
    windows: tuple = ()
    channels: tuple = ()
    skipped: tuple = ()

    def ended(self, now):
        return bool(self.windows) and all(stop is not None and stop <= now for _, stop in self.windows)

    def active(self, now):
        return any((start is None or start <= now) and (stop is None or now < stop)
                   for start, stop in self.windows)


def parse_origin(line):
    parts = line[2:].split()
    if (len(parts) != 6 or parts[3] != "IN" or parts[4] not in {"IP4", "IP6"}
            or not all(re.fullmatch(r"[0-9]{1,20}", item) for item in parts[1:3])):
        raise Rejected("bad_origin")
    username, session_id, version, net, family, host = parts
    return (username, int(session_id), net, family, host.lower()), int(version)


def timing(lines):
    windows = []
    for line in lines:
        if not line.startswith("t="):
            continue
        parts = line[2:].split()
        if len(parts) != 2 or not all(re.fullmatch(r"[0-9]{1,20}", part) for part in parts):
            raise Rejected("bad_timing")
        start, stop = map(int, parts)
        if stop and stop <= start:
            raise Rejected("bad_timing")
        windows.append((start - NTP_OFFSET if start else None, stop - NTP_OFFSET if stop else None))
    if not windows:
        raise Rejected("bad_timing")
    return tuple(windows)


def group_address(lines):
    connections = [line[2:].split() for line in lines if line.startswith("c=")]
    if len(connections) != 1:
        raise ValueError
    net, family, target = connections[0]
    parts = target.split("/")
    if net != "IN" or family != "IP4" or len(parts) > 3 or (len(parts) == 3 and parts[2] != "1"):
        raise ValueError
    if len(parts) >= 2 and not re.fullmatch(r"[0-9]{1,3}", parts[1]):
        raise ValueError
    if len(parts) >= 2 and int(parts[1]) > 255:
        raise ValueError
    address = IPv4Address(parts[0])
    if not address.is_multicast or address in LOCAL_CONTROL:
        raise ValueError
    return address


def filter_source(group, media, session):
    prefix = "a=source-filter:"
    filters = [line[len(prefix):].split() for line in media if line.startswith(prefix)]
    filters = filters or [line[len(prefix):].split() for line in session if line.startswith(prefix)]
    if not filters and group not in SSM:
        return None
    if len(filters) != 1 or len(filters[0]) != 5:
        raise Rejected("ssm_needs_single_source")
    mode, net, family, destination, source_ip = filters[0]
    if (mode, net, family) != ("incl", "IN", "IP4") or destination not in {"*", str(group)}:
        raise Rejected("unsupported_source_filter")
    try:
        source = IPv4Address(source_ip)
    except ValueError:
        raise Rejected("invalid_ssm_source") from None
    if not 0 < source.packed[0] < 224 or source.is_loopback or source.is_link_local:
        raise Rejected("invalid_ssm_source")
    return str(source)


def media_channel(section, session, name):
    medium, port, transport, *formats = section[0][2:].split()
    if medium not in {"video", "audio", "application"} or not re.fullmatch(r"[0-9]{1,5}", port):
        raise ValueError
    if not 1 <= int(port) <= 65535 or not formats:
        raise ValueError
    transport = transport.upper()
    if transport in {"RTP/AVP", "RTP/AVPF"}:
        # A mixed payload stream could carry another codec on the same socket.
        mapped = {}
        for line in section:
            match = re.fullmatch(r"a=rtpmap:([0-9]+)\s+(\S+)", line, re.IGNORECASE)
            if match:
                mapped[match[1]] = match[2].upper()
        if not all(mapped.get(fmt, "MP2T/90000" if fmt == "33" else "") == "MP2T/90000"
                   for fmt in formats):
            raise ValueError
        protocol = "rtp"
    elif transport in {"UDP", "UDP/MP2T"}:
        protocol = "udp"
    else:
        raise ValueError
    connections = section if any(line.startswith("c=") for line in section) else session
    group = group_address(connections)
    source = filter_source(group, section, session)
    return Channel(name, str(group), int(port), protocol, source)


def parse_packet(data):
    if not 8 <= len(data) <= MAX_DATAGRAM:
        raise Rejected("bad_packet_size")
    flags, auth = data[:2]
    if flags >> 5 != 1:
        raise Rejected("unsupported_sap_version")
    if flags & 2 or auth:
        raise Rejected("encrypted_or_authenticated")
    header = 20 if flags & 16 else 8
    if len(data) <= header:
        raise Rejected("truncated_header")
    sender = ip_address(data[4:header])
    if sender.is_unspecified or sender.is_multicast:
        raise Rejected("bad_sap_origin")
    deletion = bool(flags & 4)
    payload = data[header:]
    if flags & 1:
        try:
            inflater = zlib.decompressobj()
            payload = inflater.decompress(payload, MAX_SDP + 1)
        except zlib.error:
            raise Rejected("bad_compression") from None
        if len(payload) > MAX_SDP or not inflater.eof or inflater.unused_data:
            raise Rejected("bad_compression")
    payload = payload.rstrip(b"\0")
    if not payload.startswith((b"v=0", b"o=")):
        mime, _, payload = payload.partition(b"\0")
        if mime.lower() != b"application/sdp":
            raise Rejected("unsupported_payload")
    try:
        lines = [line.strip() for line in payload.decode("utf-8").split("\n") if line.strip()]
    except UnicodeError:
        raise Rejected("bad_encoding") from None
    origins = [line for line in lines if line.startswith("o=")]
    if len(origins) != 1:
        raise Rejected("bad_origin")
    session_id, version = parse_origin(origins[0])
    if deletion:
        return Announcement(str(sender), session_id, version, True)
    if lines[0] != "v=0":
        raise Rejected("bad_sdp_version")
    session = []
    media = []
    current = session
    for line in lines:
        if line.startswith("m="):
            current = []
            media.append(current)
            if len(media) > MAX_MEDIA:
                raise Rejected("too_many_media")
        current.append(line)
    name = next((line[2:] for line in session if line.startswith("s=")), "")
    name = " ".join("".join(char if char.isprintable() else " " for char in name).split())
    windows = timing(session)
    channels = []
    skipped = []
    for section in media:
        try:
            channels.append(media_channel(section, session, name[:160] or "IPTV"))
        except Rejected as exc:
            skipped.append(str(exc))
        except ValueError:
            skipped.append("unsupported_media")
    return Announcement(str(sender), session_id, version, False, windows, tuple(channels),
                        tuple(skipped))
