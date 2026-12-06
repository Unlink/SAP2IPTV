import base64
import binascii
import json
import logging
import math
import os
import tempfile
import threading
import time
from collections import Counter
from dataclasses import dataclass

from .config import allowed
from .sap import Announcement, Rejected, parse_packet


LOG = logging.getLogger(__name__)
MAX_CACHE_BYTES = 48 * 1024 * 1024


@dataclass(frozen=True)
class Entry:
    announcement: Announcement
    peer: str
    received_at: float
    packet: bytes


class Catalog:
    def __init__(self, settings):
        self.settings = settings
        self.entries = {}
        self.lock = threading.Lock()
        self.counters = Counter()
        self.last_packet_at = None
        self.last_announcement_at = None
        self.dirty = True
        self.cache_ok = False

    def count(self, name):
        with self.lock:
            self.counters[name] += 1

    def ingest(self, packet, peer, now=None):
        now = time.time() if now is None else now
        with self.lock:
            self.last_packet_at = now
            self.counters["sap_packets"] += 1
            try:
                self._apply(packet, peer, now)
            except Rejected as exc:
                self.counters[str(exc)] += 1

    def _apply(self, data, peer, received_at, now=None, restoring=False):
        now = received_at if now is None else now
        if not allowed(peer, self.settings.sap_senders):
            raise Rejected("sender_denied")
        announcement = parse_packet(data)
        key = (peer, announcement.sender, announcement.session)
        current = self.entries.get(key)
        if announcement.deletion:
            if not restoring and current and announcement.version == current.announcement.version:
                del self.entries[key]
                self.counters["deleted"] += 1
                self.dirty = True
            elif not restoring:
                self.counters["unmatched_deletion"] += 1
            return
        if current and announcement.version < current.announcement.version:
            raise Rejected("older_version")
        if announcement.ended(now) or received_at + self.settings.ttl <= now:
            raise Rejected("expired_announcement")
        if not restoring:
            self.counters.update(announcement.skipped)
            self.counters["media_denied"] += sum(
                not allowed(channel.group, self.settings.media_groups)
                for channel in announcement.channels
            )
        if key not in self.entries and len(self.entries) >= self.settings.max_sessions:
            raise Rejected("catalog_full")
        # Keep versions with unsupported media so they can supersede an older playable version.
        self.entries[key] = Entry(announcement, peer, received_at, data)
        if not restoring:
            self.last_announcement_at = received_at
            self.counters["announcements"] += 1
            self.dirty = True

    def _expired(self, entry, now):
        return (entry.received_at + self.settings.ttl <= now or entry.announcement.ended(now))

    def expire(self, now=None):
        now = time.time() if now is None else now
        with self.lock:
            expired = [key for key, entry in self.entries.items() if self._expired(entry, now)]
            for key in expired:
                del self.entries[key]
            if expired:
                self.counters["expired"] += len(expired)
                self.dirty = True

    def channels(self, now=None):
        now = time.time() if now is None else now
        with self.lock:
            entries = tuple(self.entries.values())
        channels = {}
        # Repeated announcements of the same relay target produce one playlist entry.
        for entry in sorted(entries, key=lambda entry: (entry.received_at, entry.peer)):
            if self._expired(entry, now) or not entry.announcement.active(now):
                continue
            for channel in entry.announcement.channels:
                if allowed(channel.group, self.settings.media_groups):
                    channels[channel.id] = channel
        return sorted(channels.values(), key=lambda channel: (channel.name.casefold(), channel.id))

    def stats(self):
        with self.lock:
            return {
                "sessions": len(self.entries),
                "last_sap_packet_at": self.last_packet_at,
                "last_announcement_at": self.last_announcement_at,
                "counters": dict(self.counters),
            }

    def _cache_scope(self):
        return [self.settings.multicast_ip, self.settings.sap_port, list(self.settings.sap_groups)]

    def load(self, now=None):
        now = time.time() if now is None else now
        try:
            with self.settings.cache_file.open("rb") as handle:
                raw = handle.read(MAX_CACHE_BYTES + 1)
            if len(raw) > MAX_CACHE_BYTES:
                raise ValueError("cache exceeds size limit")
            stored = json.loads(raw)
            if (stored.get("version") != 1 or stored.get("scope") != self._cache_scope()
                    or not isinstance(stored.get("records"), list)):
                raise ValueError("cache has a different format or SAP scope")
        except FileNotFoundError:
            return 0
        except (OSError, ValueError, AttributeError, RecursionError) as exc:
            LOG.warning("Cache load skipped: %s", exc)
            return 0
        with self.lock:
            for record in stored["records"][:self.settings.max_sessions]:
                try:
                    stamp = float(record["received_at"])
                    if not math.isfinite(stamp) or stamp > now:
                        continue
                    data = base64.b64decode(record["packet"], validate=True)
                    self._apply(data, record["peer"], stamp, now, restoring=True)
                except (KeyError, TypeError, ValueError, binascii.Error):
                    continue
            self.counters["restored"] = len(self.entries)
            return len(self.entries)

    def save(self):
        # Only the main loop writes. HTTP readers take short in-memory snapshots.
        with self.lock:
            if not self.dirty:
                return
            entries = tuple(self.entries.values())
            self.dirty = False
        path = self.settings.cache_file
        temporary = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                             prefix=".sap2iptv-", delete=False) as handle:
                temporary = handle.name
                json.dump({"version": 1, "scope": self._cache_scope(), "records": [
                    {"peer": entry.peer, "received_at": entry.received_at,
                     "packet": base64.b64encode(entry.packet).decode("ascii")}
                    for entry in entries
                ]}, handle, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
            temporary = None
            self.cache_ok = True
        except OSError as exc:
            LOG.error("Cache write failed: %s", exc)
            self.count("cache_errors")
            self.cache_ok = False
            with self.lock:
                self.dirty = True
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except OSError:
                    LOG.warning("Could not remove temporary cache file")
