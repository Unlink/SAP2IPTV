# SAP2IPTV

SAP2IPTV discovers IPTV channels from SAP/SDP announcements and makes their multicast UDP or RTP streams available over HTTP. It generates an up-to-date M3U playlist, serves a searchable channel list, and exposes a small API for monitoring. Any compatible IPTV client can use the playlist or the individual stream URLs. Examples include VLC and Jellyfin's M3U tuner.

```text
SAP/SDP announcements ──► Channel catalog ──► M3U, web UI, API
Multicast UDP/RTP     ──► udpxy           ──► HTTP MPEG-TS
```

udpxy joins a media group on demand when a client opens a stream. The SAP subscriber keeps discovering channels independently of playback.

## Quick start

You need a Linux host with Docker Compose and an IPv4 interface that can receive the SAP announcements and IPTV multicast. SAP2IPTV runs in one container using host networking so it can join multicast groups on that interface.

```bash
git clone https://github.com/Unlink/SAP2IPTV.git
cd SAP2IPTV
cp .env.example .env
ip -br -4 addr
```

Set `MULTICAST_IP` in `.env` to the local IPv4 address of the interface that receives IPTV. Set `SAP_GROUPS` and `SAP_PORT` if the feed uses a different announcement address or port.

```bash
docker compose config --quiet
docker compose up -d --build
docker compose logs --tail=80 sap2iptv
curl -fsS http://127.0.0.1:8080/healthz
```

Open `http://127.0.0.1:8080/` on the host, or load `http://127.0.0.1:8080/playlist.m3u` in an IPTV client. It may take several minutes for the first SAP announcement to arrive.

To serve a client on another device, bind to a host address the client can reach and allow the client's source IP. This example uses `192.168.10.50` for the server and `192.168.10.60` for the client.

```dotenv
HTTP_BIND=192.168.10.50
HTTP_PORT=8080
PUBLIC_BASE_URL=http://192.168.10.50:8080
HTTP_ALLOWED_CIDRS=127.0.0.0/8,192.168.10.60/32
```

After updating `.env`, run `docker compose up -d` and use `http://192.168.10.50:8080/playlist.m3u` from the client. Keep loopback in the allowlist for the container's health check. `docker compose down` stops the service and keeps the catalog volume. Adding `-v` removes the volume.

## Configuration

| Variable | Default | Description |
|---|---|---|
| `MULTICAST_IP` | `0.0.0.0` | Local IPv4 interface address for SAP and udpxy. With multiple interfaces, specify the address explicitly. |
| `SAP_GROUPS` | `224.2.127.254` | Comma-separated list of up to 16 IPv4 any-source multicast groups for SAP. |
| `SAP_PORT` | `9875` | UDP port shared by the configured SAP groups. |
| `SAP_SENDER_CIDRS` | `0.0.0.0/0` | Allowed source IPv4 networks for SAP datagrams. Narrow this to your feed's sender ranges when known. |
| `MEDIA_ALLOWED_CIDRS` | `239.0.0.0/8,232.0.0.0/8` | Allowed media destination ranges. The link-local control block `224.0.0.0/24` is excluded. |
| `SAP_TTL_SECONDS` | `3600` | Maximum age since the last valid announcement. Use a value that accommodates the feed's announcement interval. |
| `MAX_SESSIONS` | `512` | Maximum number of cached SAP sessions. Up to 16 media sections are accepted per announcement. |
| `HTTP_BIND`, `HTTP_PORT` | `127.0.0.1`, `8080` | IPv4 address and TCP port for the web UI, API, playlist, and streams. |
| `HTTP_ALLOWED_CIDRS` | `127.0.0.0/8` | Comma-separated allowlist of client IPv4 networks. |
| `PUBLIC_BASE_URL` | `http://127.0.0.1:8080` | Origin embedded in playlist and API stream URLs. Set it to the address clients can reach, without a path or query. HTTPS requires a separate TLS endpoint. |
| `UDPXY_BIND`, `UDPXY_PORT` | `127.0.0.1`, `4022` | udpxy listener. The bind address must be in `127.0.0.0/8`. |
| `MAX_STREAMS` | `4` | Maximum number of simultaneous HTTP streams. |
| `STREAM_TIMEOUT_SECONDS` | `8` | udpxy multicast receive timeout. The HTTP connection to udpxy uses one additional second. |
| `CACHE_FILE`, `CACHE_INTERVAL_SECONDS` | `/data/catalog.json`, `5` | Path and write interval for the persistent catalog. |

The HTTP allowlist uses the TCP peer address and ignores forwarded headers. Clients behind the same NAT or proxy may share a source address. Use a trusted network and restrict the listener and allowlist to intended clients. Check that you have permission to relay the channels, especially when making them available remotely.

The cache uses atomic file replacement and restores unexpired announcements for the same SAP listener configuration. The current sender and media filters still apply. Channel IDs are derived from the protocol, group, port, and optional source, so duplicate announcements for the same stream produce one playlist entry.

## HTTP endpoints

| GET | Response |
|---|---|
| `/` | Searchable channel list, service status, and playlist link. |
| `/playlist.m3u` | Current UTF-8 Extended M3U playlist. An empty catalog returns the `#EXTM3U` header. |
| `/api/channels` | Channel IDs, names, multicast endpoints, optional source addresses, and stream URLs. |
| `/api/stats` | SAP timestamps, packet counters, catalog size, active streams, and health. |
| `/healthz` | SAP listener, udpxy, and cache status. Returns 200 or 503. A healthy service can have an empty catalog. |
| `/stream/<id>` | Live MPEG-TS. Returns 404 for an unavailable channel, 502 when udpxy cannot supply data, or 503 when the stream limit is reached. |

## Supported streams and announcements

- **SAP/SDP.** SAP version 1 with plain or zlib-compressed SDP, with or without the `application/sdp` MIME header. Signed and encrypted announcements are unsupported. Matching deletion messages, SDP `t=` windows, and the announcement timeout remove entries from the playlist. SDP repeat schedules (`r=`) are unsupported. [SAP specification](https://www.rfc-editor.org/rfc/rfc2974.html) · [SDP specification](https://www.rfc-editor.org/rfc/rfc8866.html)
- **IPv4 UDP and RTP.** MPEG-TS over UDP and MPEG-TS over RTP. RTP must declare payload type 33 or map its payload type to `MP2T/90000`. udpxy strips RTP encapsulation. Transcoding, DRM handling, EPG generation, and combining separate RTP audio and video tracks are outside the relay's scope. [udpxy documentation](https://github.com/pcherenkov/udpxy/blob/31d4bcfabaade59d3efdee015df7979febf76bae/chipmunk/doc/en/udpxy.1)
- **Source-specific multicast (SSM).** Groups in `232.0.0.0/8` require a matching `a=source-filter: incl IN IP4` with exactly one source. A valid single-source filter is also honored outside that range. The media-level filter overrides the session-level filter. Streams that require an unsupported or missing source filter are skipped. The network path must support IGMPv3 for SSM. [SDP source filters](https://www.rfc-editor.org/rfc/rfc4570.html)
- **Relay capacity.** Each HTTP viewer uses one udpxy relay slot, even when viewers open the same channel. Four concurrent streams at 8 Mb/s each require about 32 Mb/s of outbound bandwidth before overhead.

## Troubleshooting

| Symptom | Check |
|---|---|
| The container cannot start | Read `docker compose logs --tail=100 sap2iptv`. Confirm that the bind and multicast addresses are assigned locally and the HTTP ports are free. |
| The playlist is empty | Inspect `sap_packets` and `last_sap_packet_at` in `/api/stats`. Check the interface, SAP group, and UDP port with `ip maddr show dev IPTV_IF` or `sudo tcpdump -ni IPTV_IF 'igmp or udp port 9875'`. Replace `IPTV_IF` with the actual interface name. |
| SAP packets arrive but no channels appear | Check `sender_denied`, `media_denied`, `unsupported_media`, and the source-filter counters. Check whether the session's time window is active. |
| A stream returns 502 or stops | Look for traffic to the channel's multicast group and port while a client requests it. For SSM, check the source address in SDP and verify that the path supports IGMPv3. |
| A client gets 403 or cannot connect | Verify the client's TCP source address, `HTTP_ALLOWED_CIDRS`, the bind address, and network reachability. Check that playlist URLs use the correct `PUBLIC_BASE_URL`. |
| Health check fails | Inspect `sap_listener`, `udpxy`, and `cache` in `/healthz`. Keep loopback in the HTTP allowlist and check that UID 10001 can write to the cache volume. |
| A stream returns 503 | Compare `active_streams` and `max_streams` in `/api/stats`. |

## Tests and container image

```bash
python -B -m unittest discover -s tests -v
docker build --target test -t sap2iptv:test .
docker pull ghcr.io/unlink/sap2iptv:latest
```

The [Docker image workflow](https://github.com/Unlink/SAP2IPTV/actions/workflows/docker.yml) runs on pushes to `main` and on manual runs. It validates Compose, runs the test suite in Docker, and checks that the Linux container starts with udpxy. Successful runs on `main` publish a `linux/amd64` image with the tags `latest` and `sha-<full commit SHA>`. If the package is private, sign in to GHCR with read access before pulling. The startup check covers the container and health endpoint. Verify reception and playback against your own multicast feed.
