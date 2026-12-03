"""Audit 2026-12-03 P1: what a caller's URL may make the service read."""

import unittest
from unittest.mock import patch

import pbn_postmortem_create as create

SAMPLE = "DDS_Camrose24_1- BENCAM22 v WBridge5.pbn"


class SourcePolicyTests(unittest.TestCase):
    def test_refuses_files_paths_and_other_schemes(self) -> None:
        for value in (
            "file:///etc/passwd.pbn",
            "/etc/hosts.pbn",
            "../secret.pbn",
            "C:\\Windows\\x.pbn",
            "README.md",
            "s3://bucket/game.pbn",
            "ftp://example.com/game.pbn",
            "https://www.bridgebase.com/tools/handviewer.html?linurl=README.md",
            "https://www.bridgebase.com/tools/handviewer.html?linurl=file:///etc/passwd",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    create.load_boards_from_source(value)

    def test_refuses_loopback_private_and_tailnet_hosts(self) -> None:
        for url in (
            "http://127.0.0.1:8522/health.pbn",
            "http://localhost/game.pbn",
            "http://10.0.0.5/game.pbn",
            "http://192.168.1.2/game.pbn",
            "http://169.254.169.254/latest.pbn",
            "http://100.101.102.103/game.pbn",
            "http://[::1]/game.pbn",
            "https://www.bridgebase.com/tools/handviewer.html?linurl=http://127.0.0.1:8520/health",
        ):
            with self.subTest(url=url):
                with patch("requests.get") as get:
                    with self.assertRaises(ValueError):
                        create.load_boards_from_source(url)
                    get.assert_not_called()

    def test_redirect_to_a_private_address_is_refused(self) -> None:
        class Redirect:
            is_redirect = True
            is_permanent_redirect = False
            headers = {"Location": "http://127.0.0.1:8522/x.pbn"}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with patch.object(create, "_check_public_host", side_effect=[None, ValueError("private")]):
            with patch("requests.get", return_value=Redirect()):
                with self.assertRaises(ValueError):
                    create._fetch_remote("https://example.com/game.pbn")

    def test_size_and_board_caps(self) -> None:
        class Big:
            is_redirect = False
            is_permanent_redirect = False
            encoding = "utf-8"

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def raise_for_status(self):
                return None

            def iter_content(self, chunk_size):
                for _ in range(create.MAX_SOURCE_BYTES // chunk_size + 2):
                    yield b"x" * chunk_size

        with patch.object(create, "_check_public_host", return_value=None):
            with patch("requests.get", return_value=Big()):
                with self.assertRaises(ValueError):
                    create._fetch_remote("https://example.com/game.pbn")
        with patch("endplay.parsers.pbn.loads", return_value=[object()] * (create.MAX_BOARDS + 1)):
            with self.assertRaises(ValueError):
                create._parse_boards("x", "pbn", "game.pbn")

    def test_shipped_sample_still_loads(self) -> None:
        self.assertIsNotNone(create.sample_file(SAMPLE))
        boards, _path, kind = create.load_boards_from_source(SAMPLE)
        self.assertEqual(kind, "pbn")
        self.assertGreater(len(boards), 0)


if __name__ == "__main__":
    unittest.main()
