#!/usr/bin/env python3
"""Unit tests for oink-ddc-sync macOS daemon, CBOR parser, config, and anonymization."""

import base64
import copy
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "macos"))

import oink_ddc_sync as sync  # noqa: E402


def _cbor_uint(major: int, value: int) -> bytes:
    prefix = major << 5
    if value < 24:
        return bytes([prefix | value])
    if value < 256:
        return bytes([prefix | 24, value])
    return bytes([prefix | 25, (value >> 8) & 0xFF, value & 0xFF])


def _cbor_bytes(b: bytes) -> bytes:
    return _cbor_uint(2, len(b)) + b


def _cbor_text(s: str) -> bytes:
    raw = s.encode("utf-8")
    return _cbor_uint(3, len(raw)) + raw


def _build_sample_catalog_b64(active_id: bytes, profiles) -> str:
    """Build a valid RFC 8949 CBOR catalog matching Oink layout-profiles-v2 format.
    Key 4 = active profile id bytes, Key 5 = list of profile maps {1: id, 2: name?}.
    """
    prof_items = []
    for pid, name in profiles:
        if name is None:
            prof_items.append(_cbor_uint(5, 1) + _cbor_uint(0, 1) + _cbor_bytes(pid))
        else:
            prof_items.append(
                _cbor_uint(5, 2)
                + _cbor_uint(0, 1)
                + _cbor_bytes(pid)
                + _cbor_uint(0, 2)
                + _cbor_text(name)
            )
    arr = _cbor_uint(4, len(prof_items)) + b"".join(prof_items)
    root = (
        _cbor_uint(5, 2)
        + _cbor_uint(0, 4)
        + _cbor_bytes(active_id)
        + _cbor_uint(0, 5)
        + arr
    )
    return base64.b64encode(root).decode("ascii")


def _make_valid_config() -> dict:
    cfg = copy.deepcopy(sync.DEFAULT_CONFIG)
    cfg["layouts"]["mac"] = "Shared-Mac"
    cfg["layouts"]["windows"] = "Shared-Win"
    cfg["inputs"]["mac"] = 16
    cfg["inputs"]["windows"] = 15
    cfg["macos"]["display_selector"] = "TEST-DISPLAY-SELECTOR"
    cfg["macos"]["log_path"] = ""
    return cfg


class TestCborDecoding(unittest.TestCase):
    def test_parse_custom_and_default_profiles(self):
        id_def = b"\x01\x02\x03\x04"
        id_mac = b"\xaa\xbb\xcc\xdd"
        id_win = b"\x11\x22\x33\x44"
        b64 = _build_sample_catalog_b64(
            active_id=id_win,
            profiles=[
                (id_def, None),
                (id_mac, "Shared-Mac"),
                (id_win, "Shared-Win"),
            ],
        )
        active, profiles = sync.parse_catalog_profiles(b64)
        self.assertEqual(active, "Shared-Win")
        self.assertEqual(len(profiles), 3)
        self.assertTrue(profiles[0]["is_default"])
        self.assertEqual(profiles[0]["name"], "(default)")
        self.assertEqual(profiles[1]["name"], "Shared-Mac")
        self.assertTrue(profiles[2]["is_active"])
        self.assertEqual(profiles[2]["id_hex"], "11223344")

    def test_decode_indefinite_array_and_map(self):
        # Indefinite map { 4: b"\x01", 5: [ {1: b"\x01", 2: "Mac"} ] }
        raw = (
            b"\xbf"  # indef map
            + _cbor_uint(0, 4)
            + _cbor_bytes(b"\x01")
            + _cbor_uint(0, 5)
            + b"\x9f"  # indef array
            + b"\xbf"
            + _cbor_uint(0, 1)
            + _cbor_bytes(b"\x01")
            + _cbor_uint(0, 2)
            + _cbor_text("Mac")
            + b"\xff\xff\xff"
        )
        b64 = base64.b64encode(raw).decode("ascii")
        active, profiles = sync.parse_catalog_profiles(b64)
        self.assertEqual(active, "Mac")
        self.assertEqual(len(profiles), 1)


class TestConfigAndHelpers(unittest.TestCase):
    def test_example_config_requires_replacing_placeholder(self):
        cfg = sync.load_config(os.path.join(REPO_ROOT, "config.example.json"))
        errors = sync.validate_config(cfg)
        self.assertTrue(any("display_selector" in e for e in errors))

    def test_valid_config_passes_and_supports_utf8_bom(self):
        cfg = _make_valid_config()
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "config.json")
            with open(p, "w", encoding="utf-8-sig") as f:
                json.dump(cfg, f)
            loaded = sync.load_config(p)
            self.assertEqual(sync.validate_config(loaded), [])

    def test_validate_rejects_same_layouts_or_inputs(self):
        cfg = _make_valid_config()
        cfg["layouts"]["windows"] = cfg["layouts"]["mac"]
        cfg["inputs"]["windows"] = cfg["inputs"]["mac"]
        errors = sync.validate_config(cfg)
        self.assertGreaterEqual(len(errors), 2)

    def test_build_m1ddc_cmd_with_and_without_selector(self):
        cmd1 = sync.build_m1ddc_cmd("/usr/local/bin/m1ddc", "UUID-1", "set", "input", 15, read_wait_ms=80)
        self.assertEqual(
            cmd1,
            ["/usr/local/bin/m1ddc", "--read-wait", "80", "display", "UUID-1", "set", "input", "15"],
        )
        cmd2 = sync.build_m1ddc_cmd("/usr/local/bin/m1ddc", "", "get", "input-alt")
        self.assertEqual(cmd2, ["/usr/local/bin/m1ddc", "get", "input-alt"])

    def test_classify_probe_output(self):
        self.assertEqual(sync.classify_probe_output(0, "16\n", 16, 15), "mac")
        self.assertEqual(sync.classify_probe_output(0, "15", 16, 15), "win")
        self.assertEqual(sync.classify_probe_output(0, "17", 16, 15), "other")
        self.assertEqual(sync.classify_probe_output(1, "DDC communication failure", 16, 15), "ddc_error")
        self.assertEqual(sync.classify_probe_output(1, "no valid reply", 16, 15), "ddc_error")
        self.assertEqual(sync.classify_probe_output(1, "Display does not exist", 16, 15), "disconnected")
        self.assertEqual(sync.classify_probe_output(1, "unexpected error", 16, 15), "unknown")

    def test_legacy_v010_config_fields_remain_valid(self):
        cfg = _make_valid_config()
        cfg["macos"]["enable_reverse_sync"] = True
        cfg["timing"]["ddc_probe_interval_sec"] = 1.5
        cfg["timing"]["ddc_debounce_count"] = 2
        cfg["timing"]["cooldown_after_oink_switch_sec"] = 6.0
        cfg["timing"]["cooldown_after_monitor_switch_sec"] = 5.0
        self.assertEqual(sync.validate_config(cfg), [])

    def test_parse_m1ddc_display_list(self):
        sample = "[1] Generic 4K Display (11111111-2222-3333-4444-555555555555)\n[2] (null) (AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE)\n"
        parsed = sync.parse_m1ddc_display_list(sample)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["index"], "1")
        self.assertEqual(parsed[0]["name"], "Generic 4K Display")
        self.assertEqual(parsed[0]["selector"], "11111111-2222-3333-4444-555555555555")
        self.assertEqual(parsed[1]["selector"], "AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE")


class TestDaemonStateMachine(unittest.TestCase):
    def test_single_side_ddc_policy(self):
        cfg = _make_valid_config()
        daemon = sync.MonitorSyncDaemon(cfg)
        daemon.last_profile = "Shared-Mac"

        with mock.patch.object(daemon, "switch_monitor_input") as mock_ddc, mock.patch.object(
            daemon, "center_cursor_on_shared_display"
        ) as mock_center:
            # Mac -> Win: Mac DOES write DDC(15), does NOT center Mac cursor
            daemon.handle_layout_change("Shared-Win", now=100.0)
            mock_ddc.assert_called_once_with(15, "layout=Shared-Win")
            mock_center.assert_not_called()

            mock_ddc.reset_mock()
            # Win -> Mac: Mac MUST NOT write DDC, DOES center Mac cursor silently
            daemon.handle_layout_change("Shared-Mac", now=110.0)
            mock_ddc.assert_not_called()
            mock_center.assert_called_once_with("layout=Shared-Mac")

    def test_run_once_never_polls_m1ddc_even_with_legacy_reverse_sync_flag(self):
        with tempfile.TemporaryDirectory() as td:
            id_mac = b"\xaa\xbb\xcc\xdd"
            id_win = b"\x11\x22\x33\x44"
            catalog_path = os.path.join(td, "catalog.json")
            with open(catalog_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "catalog_cbor": _build_sample_catalog_b64(
                            active_id=id_mac,
                            profiles=[(id_mac, "Shared-Mac"), (id_win, "Shared-Win")],
                        )
                    },
                    f,
                )

            cfg = _make_valid_config()
            cfg["macos"]["oink_profiles_dir"] = td
            cfg["macos"]["enable_reverse_sync"] = True
            daemon = sync.MonitorSyncDaemon(cfg)
            st = os.stat(catalog_path)
            daemon.last_path = catalog_path
            daemon.last_stat = (st.st_ino, st.st_mtime_ns, st.st_size)
            daemon.last_profile = "Shared-Mac"

            with mock.patch.object(daemon, "probe_monitor_state") as mock_probe, mock.patch.object(
                daemon, "switch_monitor_input"
            ) as mock_ddc, mock.patch.object(
                daemon, "center_cursor_on_shared_display"
            ) as mock_center:
                # Repeated idle ticks must never touch DDC/CI
                for t in (1.0, 3.0, 5.0, 10.0, 30.0):
                    daemon.run_once(now=t)
                mock_probe.assert_not_called()
                mock_ddc.assert_not_called()
                mock_center.assert_not_called()

                # Event-driven layout change Mac -> Win writes DDC once, still no probe
                with open(catalog_path, "w", encoding="utf-8") as f:
                    json.dump(
                        {
                            "catalog_cbor": _build_sample_catalog_b64(
                                active_id=id_win,
                                profiles=[(id_mac, "Shared-Mac"), (id_win, "Shared-Win")],
                            ),
                            "seq": 2,
                        },
                        f,
                    )
                daemon.run_once(now=31.0)
                mock_probe.assert_not_called()
                mock_ddc.assert_called_once_with(15, "layout=Shared-Win")
                mock_center.assert_not_called()

                # Event-driven layout change Win -> Mac skips DDC and centers cursor
                mock_ddc.reset_mock()
                prev_mtime_ns = os.stat(catalog_path).st_mtime_ns
                with open(catalog_path, "w", encoding="utf-8") as f:
                    json.dump(
                        {
                            "catalog_cbor": _build_sample_catalog_b64(
                                active_id=id_mac,
                                profiles=[(id_mac, "Shared-Mac"), (id_win, "Shared-Win")],
                            ),
                            "seq": 3,
                        },
                        f,
                    )
                # Ensure deterministic mtime advance on filesystems with coarse timer resolution (e.g. Windows NTFS)
                next_mtime_ns = prev_mtime_ns + 1_000_000_000
                os.utime(catalog_path, ns=(next_mtime_ns, next_mtime_ns))
                daemon.run_once(now=35.0)
                mock_probe.assert_not_called()
                mock_ddc.assert_not_called()
                mock_center.assert_called_once_with("layout=Shared-Mac")


class TestRepositoryHygiene(unittest.TestCase):
    def test_no_hardcoded_home_paths_or_personal_launch_labels(self):
        import re

        hardcoded_user_path = re.compile(r"(/Users/[A-Za-z0-9._-]+|C:\\Users\\[A-Za-z0-9._-]+)")
        for root, dirs, files in os.walk(REPO_ROOT):
            dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
            for fname in files:
                fpath = os.path.join(root, fname)
                if os.path.abspath(fpath) == os.path.abspath(__file__):
                    continue
                with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()
                m = hardcoded_user_path.search(content)
                self.assertIsNone(
                    m,
                    f"Found hardcoded user home path {m.group(0) if m else ''} in {fpath}",
                )


if __name__ == "__main__":
    unittest.main()
