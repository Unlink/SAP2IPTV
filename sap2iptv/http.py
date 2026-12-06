import http.client
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .config import allowed


STATIC = Path(__file__).with_name("web")
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
STREAM_TYPE = "video/mp2t"


class Service:
    def __init__(self, settings, catalog):
        self.settings = settings
        self.catalog = catalog
        self.backend_ok = False
        self.sap_ok = False
        self.stream_slots = threading.BoundedSemaphore(settings.stream_limit)
        self.stream_lock = threading.Lock()
        self.active_streams = 0
        self.started = time.monotonic()

    def health(self):
        state = {"sap_listener": self.sap_ok, "udpxy": self.backend_ok,
                 "cache": self.catalog.cache_ok}
        return {"ok": all(state.values()), **state}

    def stats(self):
        with self.stream_lock:
            active = self.active_streams
        return {
            **self.catalog.stats(),
            "channels": len(self.catalog.channels()),
            "active_streams": active,
            "max_streams": self.settings.stream_limit,
            "uptime_seconds": int(time.monotonic() - self.started),
            "health": self.health(),
        }

    def channel_url(self, channel):
        return f"{self.settings.public_url}/stream/{channel.id}"


class HttpServer(ThreadingHTTPServer):
    request_queue_size = 32

    def __init__(self, address, service):
        self.service = service
        self.request_slots = threading.BoundedSemaphore(service.settings.stream_limit + 16)
        super().__init__(address, Handler)

    def process_request(self, request, client_address):
        if not self.request_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.request_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.request_slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "SAP2IPTV"
    sys_version = ""
    timeout = 5

    def log_message(self, *_):
        # SAP values and request paths need not appear in the logs.
        pass

    def do_GET(self):
        self.dispatch()

    def do_HEAD(self):
        self.dispatch()

    def dispatch(self):
        service = self.server.service
        if not allowed(self.client_address[0], service.settings.http_clients):
            service.catalog.count("http_denied")
            self.write_json(403, {"error": "access_denied"})
            return
        path = self.path.partition("?")[0]
        if path in FILES:
            filename, content_type = FILES[path]
            self.reply(200, content_type, (STATIC / filename).read_bytes())
        elif path == "/healthz":
            state = service.health()
            self.write_json(200 if state["ok"] else 503, state)
        elif path == "/api/stats":
            self.write_json(200, service.stats())
        elif path in {"/api/channels", "/playlist.m3u"}:
            channels = service.catalog.channels()
            if path == "/playlist.m3u":
                lines = ["#EXTM3U"]
                for channel in channels:
                    lines.extend((f'#EXTINF:-1 tvg-id="{channel.id}",{channel.name}',
                                  service.channel_url(channel)))
                self.reply(200, "audio/x-mpegurl; charset=utf-8", ("\n".join(lines) + "\n").encode())
            else:
                self.write_json(200, {"channels": [
                    {"id": channel.id, "name": channel.name, "group": channel.group,
                     "port": channel.port, "protocol": channel.protocol, "source": channel.source,
                     "url": service.channel_url(channel)}
                    for channel in channels
                ]})
        elif re.fullmatch(r"/stream/[0-9a-f]{24}", path):
            channel = next((item for item in service.catalog.channels()
                            if item.id == path.rsplit("/", 1)[-1]), None)
            if channel is None:
                self.write_json(404, {"error": "channel_unavailable"})
            elif self.command == "HEAD":
                self.headers_for(200, STREAM_TYPE)
            else:
                self.relay(service, channel)
        else:
            self.write_json(404, {"error": "not_found"})

    def headers_for(self, status, content_type, length=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()

    def reply(self, status, content_type, body):
        try:
            self.headers_for(status, content_type, len(body))
            if self.command != "HEAD":
                self.wfile.write(body)
        except OSError:
            pass

    def write_json(self, status, body):
        self.reply(status, "application/json; charset=utf-8",
                   json.dumps(body, ensure_ascii=False).encode("utf-8"))

    def relay(self, service, channel):
        if not service.stream_slots.acquire(blocking=False):
            service.catalog.count("stream_limit_reached")
            self.write_json(503, {"error": "stream_limit_reached"})
            return
        with service.stream_lock:
            service.active_streams += 1
        conn = http.client.HTTPConnection(service.settings.udpxy_bind, service.settings.udpxy_port,
                                          timeout=service.settings.stream_timeout + 1)
        try:
            conn.request("GET", channel.udpxy_path)
            with conn.getresponse() as response:
                first = response.read1(65536) if response.status == 200 else b""
                if not first:
                    service.catalog.count("stream_unavailable")
                    self.write_json(502, {"error": "no_data_from_udpxy"})
                    return
                service.catalog.count("streams_started")
                self.send_stream(service, response, first)
        except (OSError, http.client.HTTPException):
            service.catalog.count("stream_backend_error")
            self.write_json(502, {"error": "udpxy_error"})
        finally:
            conn.close()
            with service.stream_lock:
                service.active_streams -= 1
            service.stream_slots.release()

    def send_stream(self, service, response, chunk):
        try:
            self.headers_for(200, STREAM_TYPE)
            while chunk:
                self.wfile.write(chunk)
                chunk = response.read1(65536)
        except (OSError, http.client.HTTPException):
            service.catalog.count("stream_interrupted")


def make_server(service, address=None):
    settings = service.settings
    return HttpServer(address or (settings.http_bind, settings.http_port), service)
