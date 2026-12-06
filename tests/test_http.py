import http.client
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from sap2iptv.catalog import Catalog
from sap2iptv.config import Settings
from sap2iptv.http import Service, make_server
from test_sap import ORIGIN, PEER, packet, sdp


class Backend(BaseHTTPRequestHandler):
    seen = []

    def do_GET(self):
        self.seen.append(self.path)
        if self.path.startswith("/rtp/"):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"test-ts")
        else:
            self.send_error(404)

    def log_message(self, *_):
        pass


class HttpTests(unittest.TestCase):
    def start(self, server):
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return server

    def setup_app(self, allowed="127.0.0.1/32"):
        backend = self.start(ThreadingHTTPServer(("127.0.0.1", 0), Backend))
        Backend.seen.clear()
        settings = Settings.from_env({"PUBLIC_BASE_URL": "http://iptv.example:8180/",
                                     "UDPXY_PORT": str(backend.server_port),
                                     "HTTP_ALLOWED_CIDRS": allowed})
        catalog = Catalog(settings)
        service = Service(settings, catalog)
        service.backend_ok = service.sap_ok = catalog.cache_ok = True
        server = self.start(make_server(service, ("127.0.0.1", 0)))
        return server, service, catalog

    def request(self, server, path, method="GET", headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=2)
        try:
            conn.request(method, path, headers=headers or {})
            with conn.getresponse() as response:
                return response.status, response.read()
        finally:
            conn.close()

    def test_dynamic_playlist_api_and_ssm_relay(self):
        server, _, catalog = self.setup_app()
        self.assertEqual(self.request(server, "/playlist.m3u"), (200, b"#EXTM3U\n"))
        catalog.ingest(packet(sdp(group="232.0.10.1/32", name='TV "Café" <script>',
                                  attributes="a=source-filter: incl IN IP4 * 192.0.2.11\r\n")), PEER)
        status, body = self.request(server, "/api/channels")
        self.assertEqual(status, 200)
        channel = json.loads(body)["channels"][0]
        self.assertEqual(channel["name"], 'TV "Café" <script>')
        path = "/stream/" + channel["id"]
        self.assertIn(("http://iptv.example:8180" + path).encode(),
                      self.request(server, "/playlist.m3u", headers={"Host": "wrong.test"})[1])
        self.assertEqual(self.request(server, path, "HEAD"), (200, b""))
        self.assertEqual(Backend.seen, [])
        self.assertEqual(self.request(server, path), (200, b"test-ts"))
        self.assertEqual(Backend.seen, ["/rtp/192.0.2.11@232.0.10.1:5000/"])
        catalog.ingest(packet(ORIGIN.format(version=1), deletion=True), PEER)
        self.assertEqual(self.request(server, path)[0], 404)

    def test_access_control_ignores_forwarding_headers(self):
        server, _, _ = self.setup_app("192.0.2.10/32")
        for path in ("/", "/api/stats", "/healthz", "/playlist.m3u", "/stream/example"):
            self.assertEqual(self.request(server, path, headers={"X-Forwarded-For": PEER})[0], 403)

    def test_status_distinguishes_empty_from_failure_and_admin_is_hidden(self):
        server, service, _ = self.setup_app()
        self.assertIn(b'id="channels"', self.request(server, "/")[1])
        self.assertEqual(self.request(server, "/app.js")[0], 200)
        self.assertEqual(self.request(server, "/style.css")[0], 200)
        self.assertEqual(self.request(server, "/healthz")[0], 200)
        self.assertEqual(json.loads(self.request(server, "/api/stats")[1])["channels"], 0)
        service.backend_ok = False
        self.assertEqual(self.request(server, "/healthz")[0], 503)
        self.assertEqual(self.request(server, "/restart/")[0], 404)

    def test_backend_failure_and_stream_limit(self):
        server, service, catalog = self.setup_app()
        catalog.ingest(packet(sdp(media="m=video 5000 udp 33")), PEER)
        path = "/stream/" + catalog.channels()[0].id
        for _ in range(service.settings.stream_limit):
            service.stream_slots.acquire()
        self.assertEqual(self.request(server, path)[0], 503)
        service.stream_slots.release()
        self.assertEqual(self.request(server, path)[0], 502)
        # Wait for the relay handler to release the only available slot.
        self.assertTrue(service.stream_slots.acquire(timeout=2))
        for _ in range(service.settings.stream_limit):
            service.stream_slots.release()
        self.assertEqual(json.loads(self.request(server, "/api/stats")[1])["active_streams"], 0)


class ConfigTests(unittest.TestCase):
    def test_rejects_broad_listener_settings_and_untrusted_url(self):
        for env in (
            {"UDPXY_BIND": "0.0.0.0"},
            {"HTTP_ALLOWED_CIDRS": "0.0.0.0/0"},
            {"PUBLIC_BASE_URL": "http://user:pass@iptv.test"},
            {"PUBLIC_BASE_URL": "https://iptv.test/root"},
            {"SAP_GROUPS": "192.0.2.1"},
            {"HTTP_PORT": "4022", "HTTP_BIND": "0.0.0.0"},
            {"MEDIA_ALLOWED_CIDRS": "192.0.2.0/24"},
        ):
            with self.subTest(env=env), self.assertRaises(ValueError):
                Settings.from_env(env)
