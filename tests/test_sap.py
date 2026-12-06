import tempfile
import unittest
import zlib
from ipaddress import IPv4Address
from pathlib import Path

from sap2iptv.catalog import Catalog
from sap2iptv.config import Settings
from sap2iptv.sap import Rejected, parse_packet


PEER = "192.0.2.10"
ORIGIN = "o=- 123 {version} IN IP4 192.0.2.10"


def sdp(media="m=video 5000 RTP/AVP 33", group="239.10.0.1/32",
        version=1, name="Test HD", attributes="", timing="0 0"):
    return (f"v=0\r\n{ORIGIN.format(version=version)}\r\ns={name}\r\n"
            f"c=IN IP4 {group}\r\nt={timing}\r\n{attributes}{media}\r\n")


def packet(description, *, deletion=False, compress=False, mime=True, msg_id=7):
    flags = 0x20 | (4 if deletion else 0) | (1 if compress else 0)
    payload = (b"application/sdp\0" if mime else b"") + description.encode()
    if compress:
        payload = zlib.compress(payload)
    return bytes([flags, 0]) + msg_id.to_bytes(2, "big") + IPv4Address(PEER).packed + payload


class ParserTests(unittest.TestCase):
    def test_compressed_rtp_and_bare_udp(self):
        rtp = parse_packet(packet(sdp(), compress=True)).channels[0]
        self.assertEqual(rtp.udpxy_path, "/rtp/239.10.0.1:5000/")
        udp = parse_packet(packet(sdp("m=video 4000 udp 33"), mime=False)).channels[0]
        self.assertEqual(udp.udpxy_path, "/udp/239.10.0.1:4000/")

    def test_media_overrides_connection_and_filter(self):
        description = sdp(
            "m=video 5000 RTP/AVP 96\r\nc=IN IP4 232.10.0.1/8\r\n"
            "a=source-filter: incl IN IP4 232.10.0.1 192.0.2.12\r\n"
            "a=rtpmap:96 MP2T/90000",
            attributes="a=source-filter: incl IN IP4 * 192.0.2.11\r\n",
        )
        self.assertEqual(parse_packet(packet(description)).channels[0].udpxy_path,
                         "/rtp/192.0.2.12@232.10.0.1:5000/")

    def test_ssm_never_falls_back_to_asm(self):
        for attribute in ("", "excl IN IP4 * 192.0.2.1",
                          "incl IN IP4 * 192.0.2.1 192.0.2.2",
                          "incl IN IP4 232.10.0.2 192.0.2.1"):
            with self.subTest(attribute=attribute):
                attributes = f"a=source-filter: {attribute}\r\n" if attribute else ""
                self.assertEqual(parse_packet(packet(sdp(group="232.10.0.1/8",
                                                         attributes=attributes))).channels, ())

    def test_filtered_asm_group_keeps_source(self):
        description = sdp(attributes="a=source-filter: incl IN IP4 * 192.0.2.11\r\n")
        self.assertIn("192.0.2.11@", parse_packet(packet(description)).channels[0].udpxy_path)

    def test_unsupported_rtp_video_and_sdp_ranges(self):
        for desc in (sdp("m=video 5000 RTP/AVP 96\r\na=rtpmap:96 H264/90000"),
                     sdp(group="239.10.0.1/32/2"), sdp("m=video 5000/2 udp 33"),
                     sdp(group="192.0.2.1")):
            with self.subTest(desc=desc):
                self.assertEqual(parse_packet(packet(desc)).channels, ())

    def test_rejects_bad_envelopes(self):
        valid = packet(sdp(), compress=True)
        for data in (b"", valid[:-2], valid + b"extra", packet("x" * 70000, compress=True),
                     bytes([valid[0] | 2]) + valid[1:], valid[:1] + b"\x01" + valid[2:]):
            with self.subTest(length=len(data)):
                with self.assertRaises(Rejected):
                    parse_packet(data)


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.settings = Settings.from_env({"CACHE_FILE": str(Path(self.directory.name) / "sap.json"),
                                           "SAP_TTL_SECONDS": "60",
                                           "SAP_SENDER_CIDRS": "192.0.2.0/24"})
        self.catalog = Catalog(self.settings)

    def test_update_refresh_and_deletion_by_matching_sender_and_version(self):
        self.catalog.ingest(packet(sdp()), PEER, 100)
        self.catalog.ingest(packet(sdp(version=2, name="Updated HD"), msg_id=8), PEER, 110)
        self.catalog.ingest(packet(sdp()), PEER, 120)
        old_delete = packet(ORIGIN.format(version=1), deletion=True)
        self.catalog.ingest(old_delete, PEER, 121)
        new_delete = packet(ORIGIN.format(version=2), deletion=True, compress=True)
        self.catalog.ingest(new_delete, "192.0.2.99", 122)
        self.assertEqual(self.catalog.channels(123)[0].name, "Updated HD")
        self.catalog.ingest(new_delete, PEER, 124)
        self.assertEqual(self.catalog.channels(124), [])

    def test_zero_hash_refresh_and_dedup(self):
        self.catalog.ingest(packet(sdp(), msg_id=0), PEER, 100)
        self.catalog.ingest(packet(sdp(), msg_id=0), PEER, 145)
        self.catalog.ingest(packet(sdp(), msg_id=0), "192.0.2.99", 145)
        self.assertEqual(len(self.catalog.channels(160)), 1)
        self.assertEqual(self.catalog.channels(205), [])

    def test_cache_restore_policy_and_expiry(self):
        self.catalog.ingest(packet(sdp()), PEER, 100)
        self.catalog.save()
        restored = Catalog(self.settings)
        self.assertEqual(restored.load(120), 1)
        self.assertEqual(len(restored.channels(125)), 1)
        self.assertEqual(restored.channels(160), [])
        self.assertEqual(Catalog(self.settings).load(161), 0)
        self.settings.cache_file.write_text("invalid", encoding="utf-8")
        self.assertEqual(Catalog(self.settings).load(125), 0)

    def test_explicit_stop_and_sender_filter(self):
        cutoff = 2208988800 + 130
        self.catalog.ingest(packet(sdp(timing=f"1 {cutoff}")), PEER, 100)
        self.catalog.ingest(packet(sdp(group="239.10.0.2")), "198.51.100.1", 101)
        self.assertEqual(len(self.catalog.channels(129)), 1)
        self.assertEqual(self.catalog.channels(130), [])


if __name__ == "__main__":
    unittest.main()
