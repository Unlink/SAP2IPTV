import http.client
import logging
import os
import selectors
import signal
import socket
import subprocess
import sys
import threading
import time
from contextlib import ExitStack

from .catalog import Catalog
from .config import Settings
from .http import Service, make_server
from .sap import MAX_DATAGRAM


LOG = logging.getLogger("sap2iptv")
# The Linux socket option is missing from some builds of Python.
IP_MULTICAST_ALL = getattr(socket, "IP_MULTICAST_ALL", 49)


def join_sap(settings, selector, stack):
    for group in settings.sap_groups:
        listener = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.setsockopt(socket.IPPROTO_IP, IP_MULTICAST_ALL, 0)
        listener.bind((group, settings.sap_port))
        membership = socket.inet_aton(group) + socket.inet_aton(settings.multicast_ip)
        listener.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)
        listener.setblocking(False)
        selector.register(listener, selectors.EVENT_READ)
        LOG.info("Listening for SAP on %s:%d via %s", group, settings.sap_port, settings.multicast_ip)


def check_http(host, port, path, source=None):
    conn = http.client.HTTPConnection(host, port, timeout=1.5, source_address=source)
    try:
        conn.request("GET", path)
        with conn.getresponse() as response:
            return response.status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def start_backend(settings):
    command = ["udpxy", "-T", "-a", settings.udpxy_bind, "-m", settings.multicast_ip,
               "-c", str(settings.stream_limit), "-p", str(settings.udpxy_port)]
    env = {key: value for key, value in os.environ.items() if not key.startswith("UDPXY_")}
    env["UDPXY_RCV_TMOUT"] = str(settings.stream_timeout)
    return subprocess.Popen(command, env=env, start_new_session=True)


def stop_backend(process):
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


def receive(selector, catalog):
    for key, _ in selector.select(timeout=0.25):
        try:
            data, peer = key.fileobj.recvfrom(MAX_DATAGRAM + 1)
        except BlockingIOError:
            continue
        catalog.ingest(data, peer[0])


def run(settings):
    if sys.platform != "linux":
        raise RuntimeError("SAP2IPTV runtime requires Linux")
    stop = threading.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stop.set())
    catalog = Catalog(settings)
    service = Service(settings, catalog)

    with ExitStack() as stack:
        selector = stack.enter_context(selectors.DefaultSelector())
        join_sap(settings, selector, stack)
        service.sap_ok = True
        server = stack.enter_context(make_server(service))
        process = start_backend(settings)
        stack.callback(stop_backend, process)
        LOG.info("Restored %d SAP sessions", catalog.load())
        stack.callback(catalog.save)
        catalog.save()
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.25},
                                  name="http", daemon=True)
        thread.start()
        stack.callback(server.shutdown)
        LOG.info("HTTP listening on %s:%d", settings.http_bind, settings.http_port)
        next_check = next_cache = 0
        while not stop.is_set():
            if process.poll() is not None:
                raise RuntimeError(f"udpxy exited with status {process.returncode}")
            if not thread.is_alive():
                raise RuntimeError("HTTP server stopped")
            receive(selector, catalog)
            now = time.monotonic()
            if now >= next_cache:
                catalog.expire()
                catalog.save()
                next_cache = now + settings.cache_interval
            if now >= next_check:
                service.backend_ok = check_http(settings.udpxy_bind, settings.udpxy_port, "/status/")
                next_check = now + 3


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        settings = Settings.from_env()
        if sys.argv[1:] == ["--healthcheck"]:
            host = "127.0.0.1" if settings.http_bind == "0.0.0.0" else settings.http_bind
            return 0 if check_http(host, settings.http_port, "/healthz", ("127.0.0.1", 0)) else 1
        if sys.argv[1:]:
            raise ValueError("Usage: python -m sap2iptv [--healthcheck]")
        run(settings)
    except (OSError, RuntimeError, ValueError) as exc:
        LOG.error("%s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
