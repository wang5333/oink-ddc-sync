#!/usr/bin/env python3
"""oink-ddc-sync (macOS): Bi-directional sync between Oink layout profiles and
a shared physical monitor's DDC/CI input source.

Unofficial companion tool for Oink (https://github.com/oinkvm/oink).

Directions:
  1. Oink layout -> Monitor DDC/CI (via m1ddc):
       Watches Oink's layout-profiles-v2/*.json (RFC 8949 catalog_cbor).
       With single_side_ddc enabled (default), macOS ONLY writes the Windows
       input code when switching to the Windows layout, and never writes DDC
       when switching back to Mac (Windows handles Win->Mac via dxva2.dll),
       avoiding dual-port VCP 0x60 collisions and black-screen re-handshakes.
  2. Physical monitor input -> Oink layout (via official oink-agent CLI):
       Polls `m1ddc get input` at low frequency with debounce, cooldown, and
       display sleep/disconnect protection, then calls
       `oink-agent call load_layout_profile` to keep Oink layouts aligned.
  3. Silent cursor centering:
       When returning to the Mac layout, calls `oink-agent return-pointer-home`
       (no toast notification) and warps the pointer to the center of the shared
       external display using CoreGraphics.
"""

import argparse
import base64
import copy
import ctypes
import glob
import json
import os
import re
import shutil
import signal
import struct
import subprocess
import sys
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

__version__ = "0.1.0"

DEFAULT_PROFILE_SENTINEL = "(default)"
PLACEHOLDER_SELECTORS = {"", "YOUR-DISPLAY-UUID-OR-INDEX", "YOUR-DISPLAY-UUID-HERE"}

COMMON_INPUT_CODES: List[Tuple[str, int]] = [
    ("DisplayPort 1 (DP1)", 15),
    ("DisplayPort 2 (DP2)", 16),
    ("HDMI 1", 17),
    ("HDMI 2", 18),
    ("USB-C / DP Alt", 27),
]

DEFAULT_CONFIG: Dict[str, Any] = {
    "layouts": {
        "mac": "Shared-Mac",
        "windows": "Shared-Win",
        "fallback_profile_ids": {
            "mac": "",
            "windows": "",
        },
    },
    "inputs": {
        "mac": 16,
        "windows": 15,
        "control": "input",
    },
    "macos": {
        "display_selector": "",
        "m1ddc_path": "",
        "oink_agent_path": "/Applications/Oink.app/Contents/MacOS/oink-agent",
        "oink_profiles_dir": "~/Library/Application Support/Oink/layout-profiles-v2",
        "log_path": "~/Library/Logs/oink-ddc-sync.log",
        "enable_reverse_sync": True,
        "center_cursor": True,
        "center_min_display_width": 2000,
        "single_side_ddc": True,
        "read_wait_ms": 0,
    },
    "windows": {
        "monitor_match": "",
        "oink_agent_path": "",
        "oink_profiles_dir": "",
        "log_path": "",
        "center_cursor": True,
        "single_side_ddc": True,
    },
    "timing": {
        "poll_interval_sec": 0.15,
        "ddc_probe_interval_sec": 1.5,
        "ddc_debounce_count": 2,
        "cooldown_after_oink_switch_sec": 6.0,
        "cooldown_after_monitor_switch_sec": 5.0,
        "cursor_recall_delay_sec": 0.25,
        "cursor_warp_delay_sec": 0.10,
    },
}


def deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    result = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = deep_merge(result[k], v)
        else:
            result[k] = copy.deepcopy(v)
    return result


def expand_path(path: str) -> str:
    return os.path.expanduser(os.path.expandvars(path)) if path else ""


def default_config_candidates() -> List[str]:
    script_dir = os.path.dirname(os.path.abspath(__file__))
    repo_root = os.path.dirname(script_dir)
    return [
        os.path.abspath("config.json"),
        expand_path("~/.config/oink-ddc-sync/config.json"),
        os.path.join(script_dir, "config.json"),
        os.path.join(repo_root, "config.json"),
    ]


def resolve_config_path(explicit_path: Optional[str]) -> Optional[str]:
    if explicit_path:
        return expand_path(explicit_path)
    for cand in default_config_candidates():
        if os.path.isfile(cand):
            return cand
    return None


def load_config(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8-sig") as f:
        user_cfg = json.load(f)
    if not isinstance(user_cfg, dict):
        raise ValueError("Configuration root must be a JSON object")
    return deep_merge(DEFAULT_CONFIG, user_cfg)


def validate_config(cfg: Dict[str, Any]) -> List[str]:
    errors: List[str] = []
    layouts = cfg.get("layouts") or {}
    inputs = cfg.get("inputs") or {}
    mac_cfg = cfg.get("macos") or {}
    timing = cfg.get("timing") or {}

    mac_layout = str(layouts.get("mac") or "").strip()
    win_layout = str(layouts.get("windows") or "").strip()
    if not mac_layout:
        errors.append("layouts.mac must be a non-empty string")
    if not win_layout:
        errors.append("layouts.windows must be a non-empty string")
    if mac_layout and win_layout and mac_layout == win_layout:
        errors.append("layouts.mac and layouts.windows must be different")

    try:
        mac_in = int(inputs.get("mac"))
        win_in = int(inputs.get("windows"))
        if mac_in <= 0 or win_in <= 0:
            errors.append("inputs.mac and inputs.windows must be positive integers")
        elif mac_in == win_in:
            errors.append("inputs.mac and inputs.windows must be different")
    except (TypeError, ValueError):
        errors.append("inputs.mac and inputs.windows must be integers")

    control = str(inputs.get("control") or "input").strip()
    if not control:
        errors.append("inputs.control must be non-empty (e.g. 'input' or 'input-alt')")

    sel = str(mac_cfg.get("display_selector") or "").strip()
    if sel in {"YOUR-DISPLAY-UUID-OR-INDEX", "YOUR-DISPLAY-UUID-HERE"}:
        errors.append(
            "macos.display_selector still has the example placeholder; "
            "run --detect or --init to set your monitor UUID/index (or leave empty for single external display)"
        )

    read_wait = mac_cfg.get("read_wait_ms", 0)
    if not isinstance(read_wait, int) or read_wait < 0 or read_wait > 1000:
        errors.append("macos.read_wait_ms must be an integer between 0 and 1000")

    for key in (
        "poll_interval_sec",
        "ddc_probe_interval_sec",
        "cooldown_after_oink_switch_sec",
        "cooldown_after_monitor_switch_sec",
        "cursor_recall_delay_sec",
        "cursor_warp_delay_sec",
    ):
        val = timing.get(key)
        if not isinstance(val, (int, float)) or val < 0:
            errors.append(f"timing.{key} must be a non-negative number")

    debounce = timing.get("ddc_debounce_count")
    if not isinstance(debounce, int) or debounce < 1:
        errors.append("timing.ddc_debounce_count must be an integer >= 1")

    return errors


def find_m1ddc(configured: str = "") -> Optional[str]:
    if configured:
        p = expand_path(configured)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    found = shutil.which("m1ddc")
    if found:
        return found
    for cand in (
        "/opt/homebrew/bin/m1ddc",
        "/usr/local/bin/m1ddc",
        expand_path("~/.local/bin/m1ddc"),
    ):
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def find_oink_agent(configured: str = "") -> Optional[str]:
    if configured:
        p = expand_path(configured)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    for cand in (
        "/Applications/Oink.app/Contents/MacOS/oink-agent",
        expand_path("~/Applications/Oink.app/Contents/MacOS/oink-agent"),
    ):
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return shutil.which("oink-agent")


# ---------------------------------------------------------------------------
# Minimal RFC 8949 CBOR decoder (standard library only)
# ---------------------------------------------------------------------------


def decode_cbor(data: bytes, pos: int = 0) -> Tuple[Any, int]:
    b = data[pos]
    pos += 1
    major, ai = b >> 5, b & 0x1F
    if ai < 24:
        val = ai
    elif ai == 24:
        val = data[pos]
        pos += 1
    elif ai == 25:
        val = struct.unpack_from(">H", data, pos)[0]
        pos += 2
    elif ai == 26:
        val = struct.unpack_from(">I", data, pos)[0]
        pos += 4
    elif ai == 27:
        val = struct.unpack_from(">Q", data, pos)[0]
        pos += 8
    elif ai == 31:
        val = None
    else:
        raise ValueError(f"unsupported CBOR additional info={ai}")

    if major == 0:
        return val, pos
    if major == 1:
        return -1 - val, pos
    if major == 2:
        if val is None:
            chunks = bytearray()
            while data[pos] != 0xFF:
                chunk, pos = decode_cbor(data, pos)
                chunks.extend(chunk)
            return bytes(chunks), pos + 1
        return data[pos : pos + val], pos + val
    if major == 3:
        if val is None:
            parts: List[str] = []
            while data[pos] != 0xFF:
                part, pos = decode_cbor(data, pos)
                parts.append(part)
            return "".join(parts), pos + 1
        return data[pos : pos + val].decode("utf-8"), pos + val
    if major == 4:
        arr = []
        if val is None:
            while data[pos] != 0xFF:
                v, pos = decode_cbor(data, pos)
                arr.append(v)
            return arr, pos + 1
        for _ in range(val):
            v, pos = decode_cbor(data, pos)
            arr.append(v)
        return arr, pos
    if major == 5:
        m = {}
        if val is None:
            while data[pos] != 0xFF:
                k, pos = decode_cbor(data, pos)
                v, pos = decode_cbor(data, pos)
                m[k] = v
            return m, pos + 1
        for _ in range(val):
            k, pos = decode_cbor(data, pos)
            v, pos = decode_cbor(data, pos)
            m[k] = v
        return m, pos
    if major == 6:
        return decode_cbor(data, pos)
    if major == 7:
        if ai == 20:
            return False, pos
        if ai == 21:
            return True, pos
        if ai in (22, 23):
            return None, pos
        if ai == 25:
            return struct.unpack_from(">e", data, pos - 2)[0], pos
        if ai == 26:
            return struct.unpack_from(">f", data, pos - 4)[0], pos
        if ai == 27:
            return struct.unpack_from(">d", data, pos - 8)[0], pos
        return None, pos
    raise ValueError(f"unsupported CBOR major type={major}")


def parse_catalog_profiles(catalog_b64: str) -> Tuple[Optional[str], List[Dict[str, Any]]]:
    """Decode Oink layout-profiles-v2 catalog_cbor.

    Returns (active_profile_name, profiles_list) where each profile entry has:
      {"id_hex": str, "name": str, "is_default": bool, "is_active": bool}
    """
    raw = base64.b64decode(catalog_b64)
    cat, _ = decode_cbor(raw)
    if not isinstance(cat, dict):
        return None, []
    active_id = cat.get(4)
    profiles: List[Dict[str, Any]] = []
    active_name: Optional[str] = None
    for prof in cat.get(5, []) or []:
        if not isinstance(prof, dict):
            continue
        pid = prof.get(1)
        custom_name = prof.get(2)
        is_default = not isinstance(custom_name, str) or not custom_name
        name = DEFAULT_PROFILE_SENTINEL if is_default else custom_name
        is_active = pid == active_id
        if is_active:
            active_name = name
        id_hex = pid.hex() if isinstance(pid, (bytes, bytearray)) else str(pid or "")
        profiles.append(
            {
                "id_hex": id_hex,
                "name": name,
                "is_default": is_default,
                "is_active": is_active,
            }
        )
    return active_name, profiles


def get_latest_catalog_file(profiles_dir: str) -> Optional[str]:
    expanded = expand_path(profiles_dir)
    files = glob.glob(os.path.join(expanded, "*.json"))
    if not files:
        return None
    return max(files, key=lambda p: os.path.getmtime(p))


def read_active_profile(path: str) -> Optional[str]:
    with open(path, "r", encoding="utf-8") as f:
        doc = json.load(f)
    b64 = doc.get("catalog_cbor")
    if not b64:
        return None
    active_name, _ = parse_catalog_profiles(b64)
    return active_name


# ---------------------------------------------------------------------------
# CoreGraphics helpers (display sleep guard & silent cursor centering)
# ---------------------------------------------------------------------------

_CG = None
_CF = None


class _CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class _CGSize(ctypes.Structure):
    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


class _CGRect(ctypes.Structure):
    _fields_ = [("origin", _CGPoint), ("size", _CGSize)]


if sys.platform == "darwin":
    try:
        _CG = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        _CF = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        _CG.CGGetOnlineDisplayList.argtypes = [
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_uint32),
        ]
        _CG.CGDisplayIsAsleep.argtypes = [ctypes.c_uint32]
        _CG.CGDisplayIsAsleep.restype = ctypes.c_bool
        _CG.CGDisplayIsBuiltin.argtypes = [ctypes.c_uint32]
        _CG.CGDisplayIsBuiltin.restype = ctypes.c_bool
        _CG.CGDisplayBounds.argtypes = [ctypes.c_uint32]
        _CG.CGDisplayBounds.restype = _CGRect
        _CG.CGMainDisplayID.restype = ctypes.c_uint32
        _CG.CGWarpMouseCursorPosition.argtypes = [_CGPoint]
        _CG.CGWarpMouseCursorPosition.restype = ctypes.c_int32
        _CG.CGAssociateMouseAndMouseCursorPosition.argtypes = [ctypes.c_bool]
        _CG.CGAssociateMouseAndMouseCursorPosition.restype = ctypes.c_int32
        _CG.CGEventCreateMouseEvent.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            _CGPoint,
            ctypes.c_uint32,
        ]
        _CG.CGEventCreateMouseEvent.restype = ctypes.c_void_p
        _CG.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
        _CF.CFRelease.argtypes = [ctypes.c_void_p]
    except Exception:
        _CG = None
        _CF = None


def all_displays_asleep() -> bool:
    if _CG is None:
        return False
    try:
        arr = (ctypes.c_uint32 * 8)()
        cnt = ctypes.c_uint32(0)
        _CG.CGGetOnlineDisplayList(8, arr, ctypes.byref(cnt))
        if cnt.value == 0:
            return True
        return all(_CG.CGDisplayIsAsleep(arr[i]) for i in range(cnt.value))
    except Exception:
        return False


def select_target_display_rect(min_width: int = 2000) -> Optional[_CGRect]:
    if _CG is None:
        return None
    arr = (ctypes.c_uint32 * 8)()
    cnt = ctypes.c_uint32(0)
    _CG.CGGetOnlineDisplayList(8, arr, ctypes.byref(cnt))
    largest_external = None
    for i in range(cnt.value):
        did = arr[i]
        if not _CG.CGDisplayIsBuiltin(did):
            r = _CG.CGDisplayBounds(did)
            if r.size.width >= min_width:
                return r
            if largest_external is None or (
                r.size.width * r.size.height
                > largest_external.size.width * largest_external.size.height
            ):
                largest_external = r
    if largest_external is not None:
        return largest_external
    return _CG.CGDisplayBounds(_CG.CGMainDisplayID())


# ---------------------------------------------------------------------------
# Pure helper functions for m1ddc command building & output classification
# ---------------------------------------------------------------------------


def build_m1ddc_cmd(
    m1ddc_bin: str,
    display_selector: str,
    action: str,
    control: str = "input",
    value: Optional[int] = None,
    read_wait_ms: int = 0,
) -> List[str]:
    cmd = [m1ddc_bin]
    if read_wait_ms and read_wait_ms > 0:
        cmd.extend(["--read-wait", str(read_wait_ms)])
    sel = (display_selector or "").strip()
    if sel and sel not in PLACEHOLDER_SELECTORS:
        cmd.extend(["display", sel])
    cmd.extend([action, control])
    if value is not None:
        cmd.append(str(value))
    return cmd


def classify_probe_output(
    returncode: int, output: str, mac_input: int, win_input: int
) -> str:
    """Classify `m1ddc get input` result into:
    'mac', 'win', 'disconnected', 'other', or 'unknown'.
    """
    text = (output or "").strip()
    if returncode == 0:
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if not lines:
            return "unknown"
        try:
            val = int(lines[-1])
        except ValueError:
            return "unknown"
        if val == mac_input:
            return "mac"
        if val == win_input:
            return "win"
        return "other"

    low = text.lower()
    if "does not exist" in low or "could not find" in low:
        return "disconnected"
    if "ddc communication failure" in low or "no valid reply" in low:
        return "win"
    return "unknown"


def parse_m1ddc_display_list(output: str) -> List[Dict[str, str]]:
    """Parse `m1ddc display list` lines like `[1] Display Name (UUID)`."""
    displays: List[Dict[str, str]] = []
    pattern = re.compile(r"^\[(\d+)\]\s*(.*?)\s*\(([^()]+)\)\s*$")
    for raw_line in (output or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = pattern.match(line)
        if m:
            idx, name, ident = m.group(1), m.group(2).strip(), m.group(3).strip()
            displays.append(
                {
                    "index": idx,
                    "name": name or "(unnamed)",
                    "selector": ident,
                    "raw": line,
                }
            )
        else:
            displays.append({"index": "", "name": line, "selector": "", "raw": line})
    return displays


def find_profile_id_in_agent_state(
    state: Dict[str, Any], target_layout: str, fallback_id: str = ""
) -> Optional[str]:
    for p in state.get("profiles") or []:
        name_obj = p.get("name") or {}
        kind = name_obj.get("kind")
        if kind == "custom" and name_obj.get("value") == target_layout:
            return p.get("id")
        if kind == "default" and target_layout in (DEFAULT_PROFILE_SENTINEL, "default"):
            return p.get("id")
    return fallback_id or None


# ---------------------------------------------------------------------------
# Sync daemon
# ---------------------------------------------------------------------------


class MonitorSyncDaemon:
    def __init__(self, config: Dict[str, Any]):
        self.cfg = config
        self.layouts = config["layouts"]
        self.inputs = config["inputs"]
        self.mac_cfg = config["macos"]
        self.timing = config["timing"]

        self.layout_mac: str = self.layouts["mac"]
        self.layout_win: str = self.layouts["windows"]
        self.fallback_ids: Dict[str, str] = {
            self.layout_mac: (self.layouts.get("fallback_profile_ids") or {}).get("mac", ""),
            self.layout_win: (self.layouts.get("fallback_profile_ids") or {}).get("windows", ""),
        }

        self.mac_input: int = int(self.inputs["mac"])
        self.win_input: int = int(self.inputs["windows"])
        self.control: str = str(self.inputs.get("control") or "input")

        self.display_selector: str = str(self.mac_cfg.get("display_selector") or "").strip()
        self.profiles_dir: str = expand_path(self.mac_cfg["oink_profiles_dir"])
        self.log_path: str = expand_path(self.mac_cfg.get("log_path", ""))
        self.m1ddc_bin: Optional[str] = find_m1ddc(self.mac_cfg.get("m1ddc_path", ""))
        self.oink_agent_bin: Optional[str] = find_oink_agent(
            self.mac_cfg.get("oink_agent_path", "")
        )
        self.enable_reverse_sync: bool = bool(self.mac_cfg.get("enable_reverse_sync", True))
        self.center_cursor: bool = bool(self.mac_cfg.get("center_cursor", True))
        self.center_min_display_width: int = int(
            self.mac_cfg.get("center_min_display_width", 2000)
        )
        self.single_side_ddc: bool = bool(self.mac_cfg.get("single_side_ddc", True))
        self.read_wait_ms: int = int(self.mac_cfg.get("read_wait_ms", 0))

        self.state_to_layout = {
            "mac": self.layout_mac,
            "win": self.layout_win,
        }

        # State machine variables
        self.running = True
        self.last_raw_probe: Optional[str] = None
        self.last_path: Optional[str] = None
        self.last_stat: Optional[Tuple[int, int, int]] = None
        self.last_profile: Optional[str] = None

        self.confirmed_monitor: Optional[str] = None
        self.pending_monitor: Optional[str] = None
        self.pending_count: int = 0
        self.startup_aligned: bool = False
        self.needs_reseed: bool = False
        self.suppress_reverse_until: float = 0.0
        self.suppress_ddc_until: float = 0.0
        self.next_probe_at: float = 0.0

    def log(self, msg: str) -> None:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{ts}] {msg}\n"
        sys.stdout.write(line)
        sys.stdout.flush()
        if self.log_path:
            try:
                os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
                with open(self.log_path, "a", encoding="utf-8") as f:
                    f.write(line)
            except OSError:
                pass

    def ddc_target_for_layout(self, layout_name: str) -> Optional[int]:
        """Determine whether Mac should send a DDC input write for `layout_name`.

        With single_side_ddc=True (recommended), Mac ONLY drives Mac->Win.
        Win->Mac is driven exclusively by Windows (dxva2.dll) to prevent
        dual-port VCP 0x60 collisions that cause black-screen re-handshakes.
        """
        if layout_name == self.layout_win:
            return self.win_input
        if layout_name == self.layout_mac and not self.single_side_ddc:
            return self.mac_input
        return None

    def center_cursor_on_shared_display(self, reason: str) -> None:
        if not self.center_cursor:
            return
        time.sleep(float(self.timing["cursor_recall_delay_sec"]))
        if self.oink_agent_bin and os.path.exists(self.oink_agent_bin):
            try:
                subprocess.run(
                    [self.oink_agent_bin, "return-pointer-home"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                )
            except Exception as exc:
                self.log(f"return-pointer-home warning ({reason}): {exc}")
        time.sleep(float(self.timing["cursor_warp_delay_sec"]))
        if _CG is None:
            return
        try:
            target_rect = select_target_display_rect(self.center_min_display_width)
            if target_rect is None:
                return
            pt = _CGPoint(
                target_rect.origin.x + target_rect.size.width / 2.0,
                target_rect.origin.y + target_rect.size.height / 2.0,
            )
            _CG.CGWarpMouseCursorPosition(pt)
            _CG.CGAssociateMouseAndMouseCursorPosition(True)
            # kCGEventMouseMoved = 5, kCGHIDEventTap = 0
            ev = _CG.CGEventCreateMouseEvent(None, 5, pt, 0)
            if ev:
                _CG.CGEventPost(0, ev)
                if _CF is not None:
                    _CF.CFRelease(ev)
            self.log(
                f"cursor centered on Mac shared display ({pt.x:.0f}, {pt.y:.0f}) [{reason}]"
            )
        except Exception as exc:
            self.log(f"cursor center warning ({reason}): {exc}")

    def probe_monitor_state(self) -> str:
        """Return 'mac', 'win', 'disconnected', 'asleep', 'other', or 'unknown'."""
        if all_displays_asleep():
            if self.last_raw_probe != "asleep":
                self.last_raw_probe = "asleep"
                self.log("probe raw: displays asleep")
            return "asleep"
        if not self.m1ddc_bin or not os.path.exists(self.m1ddc_bin):
            return "unknown"
        cmd = build_m1ddc_cmd(
            self.m1ddc_bin,
            self.display_selector,
            "get",
            control=self.control,
            read_wait_ms=self.read_wait_ms,
        )
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=2.5)
            out = (res.stdout + res.stderr).strip()
            raw_sig = f"rc={res.returncode} out={out!r}"
            if raw_sig != self.last_raw_probe:
                self.last_raw_probe = raw_sig
                self.log(f"probe raw changed: {raw_sig}")
            return classify_probe_output(
                res.returncode, out, self.mac_input, self.win_input
            )
        except subprocess.TimeoutExpired:
            if self.last_raw_probe != "timeout":
                self.last_raw_probe = "timeout"
                self.log("probe raw changed: timeout")
            return "unknown"
        except Exception as exc:
            self.log(f"probe warning: {exc}")
            return "unknown"

    def switch_monitor_input(self, code: int, reason: str) -> bool:
        if not self.m1ddc_bin or not os.path.exists(self.m1ddc_bin):
            self.log("m1ddc binary not found; cannot send DDC input switch")
            return False
        cmd = build_m1ddc_cmd(
            self.m1ddc_bin,
            self.display_selector,
            "set",
            control=self.control,
            value=code,
            read_wait_ms=self.read_wait_ms,
        )
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=3)
            out = (res.stdout + res.stderr).strip()
            if res.returncode == 0:
                self.log(f"DDC set {self.control}={code} ({reason}): {out}")
                return True
            self.log(f"DDC set {self.control}={code} ({reason}) rc={res.returncode}: {out}")
            return False
        except Exception as exc:
            self.log(f"DDC error ({reason}): {exc}")
            return False

    def switch_oink_layout(self, target_layout: str, reason: str) -> bool:
        """Switch Oink layout via the official oink-agent CLI."""
        if not self.oink_agent_bin or not os.path.exists(self.oink_agent_bin):
            self.log("oink-agent binary not found; cannot switch Oink layout")
            return False

        for attempt in range(2):
            try:
                res = subprocess.run(
                    [self.oink_agent_bin, "call", "layout_profiles"],
                    capture_output=True,
                    text=True,
                    timeout=4,
                )
                if res.returncode != 0:
                    self.log(
                        f"oink-agent layout_profiles rc={res.returncode}: "
                        f"{(res.stdout + res.stderr).strip()}"
                    )
                    return False
                state = json.loads(res.stdout)
                op = state.get("operation") or {}
                if op.get("status") == "running" and attempt == 0:
                    time.sleep(0.4)
                    continue

                target_id = find_profile_id_in_agent_state(
                    state, target_layout, self.fallback_ids.get(target_layout, "")
                )
                if not target_id:
                    self.log(f"reverse sync: profile id not found for {target_layout!r}")
                    return False

                if state.get("active_profile_id") == target_id:
                    self.log(f"reverse sync ({reason}): Oink already on {target_layout!r}")
                    return True

                token = state.get("token")
                if not token:
                    self.log("reverse sync: missing layout_profiles token")
                    return False

                payload = json.dumps(
                    {
                        "request_id": str(uuid.uuid4()),
                        "expected_token": token,
                        "profile_id": target_id,
                    }
                )
                res2 = subprocess.run(
                    [self.oink_agent_bin, "call", "load_layout_profile", payload],
                    capture_output=True,
                    text=True,
                    timeout=6,
                )
                out2 = (res2.stdout + res2.stderr).strip()
                if res2.returncode == 0:
                    try:
                        reply = json.loads(res2.stdout)
                        if reply.get("error"):
                            self.log(
                                f"reverse sync attempt {attempt + 1} error: {reply['error']}"
                            )
                            time.sleep(0.25)
                            continue
                    except Exception:
                        pass
                    self.log(
                        f"reverse sync ({reason}): switched Oink layout -> {target_layout!r}"
                    )
                    return True
                self.log(f"reverse sync attempt {attempt + 1} rc={res2.returncode}: {out2}")
                time.sleep(0.25)
            except Exception as exc:
                self.log(f"reverse sync exception (attempt {attempt + 1}): {exc}")
                time.sleep(0.25)
        return False

    def handle_layout_change(self, new_profile: str, now: float) -> None:
        prev_profile = self.last_profile
        self.last_profile = new_profile
        if now < self.suppress_ddc_until:
            self.log(
                f"layout changed: {prev_profile!r} -> {new_profile!r} "
                "(from reverse sync, skip DDC)"
            )
            return

        self.log(f"layout changed: {prev_profile!r} -> {new_profile!r}")
        if new_profile in (self.layout_mac, self.layout_win):
            self.suppress_reverse_until = now + float(
                self.timing["cooldown_after_oink_switch_sec"]
            )
            self.needs_reseed = True
            self.pending_monitor = None
            self.pending_count = 0

        target_input = self.ddc_target_for_layout(new_profile)
        if target_input is not None:
            expected_state = "win" if new_profile == self.layout_win else "mac"
            if self.confirmed_monitor != expected_state:
                self.switch_monitor_input(target_input, f"layout={new_profile}")
            else:
                self.log(
                    f"monitor already confirmed on {self.confirmed_monitor}, skip DDC write"
                )
        elif new_profile == self.layout_mac:
            self.log(
                f"layout={new_profile!r}: skipping Mac-side DDC write "
                "(single-side mode: Windows handles Win->Mac switch)"
            )

        if new_profile == self.layout_mac:
            self.center_cursor_on_shared_display(f"layout={new_profile}")

    def handle_probe_observation(self, obs: str, now: float) -> None:
        if obs in ("disconnected", "asleep"):
            if not self.needs_reseed and self.confirmed_monitor is not None:
                self.log(f"monitor state={obs}; pausing reverse sync until back online")
            self.needs_reseed = True
            self.pending_monitor = None
            self.pending_count = 0
            return

        if obs not in ("mac", "win"):
            return

        if obs == self.pending_monitor:
            self.pending_count += 1
        else:
            self.pending_monitor = obs
            self.pending_count = 1

        if self.pending_count < int(self.timing["ddc_debounce_count"]):
            return

        if self.confirmed_monitor is None:
            self.confirmed_monitor = obs
            self.log(f"initial physical monitor state confirmed: {self.confirmed_monitor}")
            if not self.startup_aligned:
                self.startup_aligned = True
                expected_layout = self.state_to_layout[self.confirmed_monitor]
                if (
                    self.last_profile in (self.layout_mac, self.layout_win)
                    and self.last_profile != expected_layout
                ):
                    self.log(
                        f"startup mismatch: monitor={self.confirmed_monitor} vs "
                        f"layout={self.last_profile!r}; auto-aligning"
                    )
                    self.suppress_ddc_until = now + float(
                        self.timing["cooldown_after_monitor_switch_sec"]
                    )
                    if self.switch_oink_layout(
                        expected_layout, f"startup monitor={self.confirmed_monitor}"
                    ):
                        self.last_profile = expected_layout
            return

        if self.needs_reseed:
            self.confirmed_monitor = obs
            self.needs_reseed = False
            self.log(f"re-seeded physical monitor baseline: {self.confirmed_monitor}")
            return

        if obs != self.confirmed_monitor:
            old_mon = self.confirmed_monitor
            self.confirmed_monitor = obs
            target_layout = self.state_to_layout[self.confirmed_monitor]
            self.log(f"physical monitor switched: {old_mon} -> {self.confirmed_monitor}")
            self.suppress_ddc_until = now + float(
                self.timing["cooldown_after_monitor_switch_sec"]
            )
            if self.switch_oink_layout(
                target_layout, f"monitor {old_mon}->{self.confirmed_monitor}"
            ):
                self.last_profile = target_layout
                self._refresh_catalog_stat()
                if target_layout == self.layout_mac:
                    self.center_cursor_on_shared_display(
                        f"monitor {old_mon}->{self.confirmed_monitor}"
                    )

    def _refresh_catalog_stat(self) -> None:
        p = get_latest_catalog_file(self.profiles_dir)
        if p and os.path.exists(p):
            st = os.stat(p)
            self.last_path = p
            self.last_stat = (st.st_ino, st.st_mtime_ns, st.st_size)

    def run_once(self, now: Optional[float] = None) -> None:
        now = time.monotonic() if now is None else now

        # 1) Forward direction: watch Oink layout catalog -> DDC / cursor center
        try:
            p = get_latest_catalog_file(self.profiles_dir)
            if p:
                st = os.stat(p)
                sig = (st.st_ino, st.st_mtime_ns, st.st_size)
                if p != self.last_path or sig != self.last_stat:
                    self.last_path = p
                    self.last_stat = sig
                    prof = read_active_profile(p)
                    if prof and prof != self.last_profile:
                        self.handle_layout_change(prof, now)
        except FileNotFoundError:
            pass
        except Exception as exc:
            self.log(f"catalog loop warning: {exc}")

        # 2) Reverse direction: probe physical monitor input -> Oink layout
        if (
            self.enable_reverse_sync
            and now >= self.next_probe_at
            and now >= self.suppress_reverse_until
        ):
            self.next_probe_at = now + float(self.timing["ddc_probe_interval_sec"])
            obs = self.probe_monitor_state()
            self.handle_probe_observation(obs, time.monotonic())

    def run_forever(self) -> None:
        def _handle_sig(signum, _frame):
            self.running = False
            self.log(f"stopping on signal {signum}")

        signal.signal(signal.SIGTERM, _handle_sig)
        signal.signal(signal.SIGINT, _handle_sig)

        p = get_latest_catalog_file(self.profiles_dir)
        if p:
            try:
                st = os.stat(p)
                self.last_path = p
                self.last_stat = (st.st_ino, st.st_mtime_ns, st.st_size)
                self.last_profile = read_active_profile(p)
            except Exception as exc:
                self.log(f"initial catalog read warning: {exc}")

        mode = "bi-directional" if self.enable_reverse_sync else "forward-only"
        self.log(
            f"oink-ddc-sync v{__version__} ({mode}, single_side_ddc={self.single_side_ddc}) "
            f"started; mac={self.layout_mac!r}({self.mac_input}) "
            f"win={self.layout_win!r}({self.win_input}) initial_layout={self.last_profile!r}"
        )

        poll_sec = float(self.timing["poll_interval_sec"])
        while self.running:
            self.run_once()
            time.sleep(poll_sec)


# ---------------------------------------------------------------------------
# Detection & interactive setup wizard
# ---------------------------------------------------------------------------


def detect_oink_layouts(
    oink_agent_bin: Optional[str], profiles_dir: str
) -> Tuple[Optional[str], List[Dict[str, Any]]]:
    if oink_agent_bin and os.path.exists(oink_agent_bin):
        try:
            res = subprocess.run(
                [oink_agent_bin, "call", "layout_profiles"],
                capture_output=True,
                text=True,
                timeout=4,
            )
            if res.returncode == 0 and res.stdout.strip():
                state = json.loads(res.stdout)
                active_id = state.get("active_profile_id")
                active_name = None
                profiles = []
                for p in state.get("profiles") or []:
                    name_obj = p.get("name") or {}
                    is_default = name_obj.get("kind") == "default"
                    name = (
                        DEFAULT_PROFILE_SENTINEL
                        if is_default
                        else str(name_obj.get("value") or "")
                    )
                    pid = str(p.get("id") or "")
                    is_active = pid == active_id
                    if is_active:
                        active_name = name
                    profiles.append(
                        {
                            "id_hex": pid,
                            "name": name,
                            "is_default": is_default,
                            "is_active": is_active,
                        }
                    )
                if profiles:
                    return active_name, profiles
        except Exception:
            pass

    latest = get_latest_catalog_file(profiles_dir)
    if latest:
        try:
            with open(latest, "r", encoding="utf-8") as f:
                doc = json.load(f)
            if doc.get("catalog_cbor"):
                return parse_catalog_profiles(doc["catalog_cbor"])
        except Exception:
            pass
    return None, []


def detect_m1ddc_displays(
    m1ddc_bin: Optional[str], control: str = "input"
) -> List[Dict[str, str]]:
    if not m1ddc_bin or not os.path.exists(m1ddc_bin):
        return []
    try:
        res = subprocess.run(
            [m1ddc_bin, "display", "list"],
            capture_output=True,
            text=True,
            timeout=4,
        )
        displays = parse_m1ddc_display_list(res.stdout + "\n" + res.stderr)
    except Exception:
        return []

    for d in displays:
        sel = d.get("selector") or d.get("index")
        if not sel:
            continue
        try:
            r2 = subprocess.run(
                build_m1ddc_cmd(m1ddc_bin, sel, "get", control=control),
                capture_output=True,
                text=True,
                timeout=2.5,
            )
            out = (r2.stdout + r2.stderr).strip()
            d["current_input"] = out.splitlines()[-1].strip() if r2.returncode == 0 and out else out
        except Exception as exc:
            d["current_input"] = f"error: {exc}"
    return displays


def print_common_inputs() -> None:
    print("Common DDC/CI VCP 0x60 input source codes:")
    for label, code in COMMON_INPUT_CODES:
        print(f"  {code:>2} = {label}")
    print("  (Some LG displays require inputs.control = \"input-alt\": DP1=208, DP2=209, HDMI1=144, HDMI2=145, USB-C=210)")


def cmd_detect(cfg: Dict[str, Any]) -> int:
    mac_cfg = cfg["macos"]
    control = str(cfg["inputs"].get("control") or "input")
    m1ddc_bin = find_m1ddc(mac_cfg.get("m1ddc_path", ""))
    oink_agent_bin = find_oink_agent(mac_cfg.get("oink_agent_path", ""))
    profiles_dir = expand_path(mac_cfg["oink_profiles_dir"])

    print(f"=== oink-ddc-sync v{__version__} environment detection (macOS) ===\n")
    print(f"m1ddc      : {m1ddc_bin or 'NOT FOUND (install via: brew install waydabber/m1ddc/m1ddc)'}")
    print(f"oink-agent : {oink_agent_bin or 'NOT FOUND (expected in /Applications/Oink.app)'}")
    print(f"profiles   : {profiles_dir}\n")

    print("[1] External displays (m1ddc display list):")
    displays = detect_m1ddc_displays(m1ddc_bin, control=control)
    if not displays:
        print("  (none detected or m1ddc unavailable)")
    else:
        for i, d in enumerate(displays, 1):
            cur = d.get("current_input", "")
            cur_str = f" | current {control}: {cur}" if cur else ""
            print(f"  {i}. {d['raw']}{cur_str}")

    print("\n[2] Oink layout profiles:")
    active_name, profiles = detect_oink_layouts(oink_agent_bin, profiles_dir)
    if not profiles:
        print("  (no Oink layout profiles found)")
    else:
        for i, p in enumerate(profiles, 1):
            mark = " *ACTIVE*" if p["is_active"] else ""
            print(f"  {i}. {p['name']}{mark}")
        if active_name:
            print(f"  Active layout: {active_name}")

    print("\n[3] Reference DDC/CI input codes:")
    print_common_inputs()
    return 0


def _prompt(text: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    val = input(f"{text}{suffix}: ").strip()
    return val if val else default


def cmd_init(target_path: str) -> int:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    m1ddc_bin = find_m1ddc()
    oink_agent_bin = find_oink_agent()
    profiles_dir = expand_path(cfg["macos"]["oink_profiles_dir"])

    print(f"=== oink-ddc-sync v{__version__} interactive setup (macOS) ===\n")
    if not m1ddc_bin:
        print("WARNING: m1ddc was not found in PATH. Install it via:")
        print("  brew install waydabber/m1ddc/m1ddc\n")

    # 1. Monitor selection
    displays = detect_m1ddc_displays(m1ddc_bin)
    default_selector = ""
    detected_mac_input = ""
    if displays:
        print("Detected displays:")
        for i, d in enumerate(displays, 1):
            cur = d.get("current_input", "")
            print(f"  {i}. {d['raw']}  (current input: {cur or 'unknown'})")
        choice = _prompt(
            "Select shared monitor number or enter a custom m1ddc selector",
            "1",
        )
        if choice.isdigit() and 1 <= int(choice) <= len(displays):
            picked = displays[int(choice) - 1]
            default_selector = picked.get("selector") or picked.get("index") or ""
            cur = picked.get("current_input", "")
            if cur.isdigit():
                detected_mac_input = cur
        else:
            default_selector = choice
    else:
        default_selector = _prompt(
            "Enter m1ddc display selector (UUID/index, or blank for single external display)",
            "",
        )

    # 2. Oink layouts
    print()
    _, profiles = detect_oink_layouts(oink_agent_bin, profiles_dir)
    if profiles:
        print("Detected Oink layout profiles:")
        for i, p in enumerate(profiles, 1):
            mark = " *ACTIVE*" if p["is_active"] else ""
            print(f"  {i}. {p['name']}{mark}")
        print("Enter either the number above or the exact layout name.")

    def _pick_layout(prompt_label: str, fallback_name: str) -> str:
        ans = _prompt(prompt_label, fallback_name)
        if profiles and ans.isdigit() and 1 <= int(ans) <= len(profiles):
            return profiles[int(ans) - 1]["name"]
        return ans

    mac_layout = _pick_layout("Oink layout name when shared monitor shows Mac", "Shared-Mac")
    win_layout = _pick_layout(
        "Oink layout name when shared monitor shows Windows", "Shared-Win"
    )

    # 3. Input codes
    print()
    print_common_inputs()
    mac_in_default = detected_mac_input or "16"
    win_in_default = "15" if mac_in_default != "15" else "16"
    mac_input = int(_prompt("DDC input code for Mac port", mac_in_default))
    win_input = int(_prompt("DDC input code for Windows port", win_in_default))
    control = _prompt("m1ddc control name ('input' or 'input-alt' for some LG monitors)", "input")

    # 4. Options
    rev = _prompt("Enable reverse sync (physical monitor button -> Oink layout)? (y/n)", "y")
    center = _prompt("Silently center cursor on shared display when returning to Mac? (y/n)", "y")

    cfg["layouts"]["mac"] = mac_layout
    cfg["layouts"]["windows"] = win_layout
    cfg["inputs"]["mac"] = mac_input
    cfg["inputs"]["windows"] = win_input
    cfg["inputs"]["control"] = control
    cfg["macos"]["display_selector"] = default_selector
    cfg["macos"]["m1ddc_path"] = m1ddc_bin or ""
    cfg["macos"]["oink_agent_path"] = (
        oink_agent_bin or "/Applications/Oink.app/Contents/MacOS/oink-agent"
    )
    cfg["macos"]["enable_reverse_sync"] = rev.lower().startswith("y")
    cfg["macos"]["center_cursor"] = center.lower().startswith("y")

    errors = validate_config(cfg)
    if errors:
        print("\nConfiguration validation failed:")
        for e in errors:
            print(f"  - {e}")
        return 1

    out_path = expand_path(target_path)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
        f.write("\n")

    print(f"\nSaved config to: {out_path}")
    print("Tip: Copy this same config.json to your Windows machine (and optionally set windows.monitor_match).")
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="oink-ddc-sync",
        description="Bi-directional sync between Oink layout profiles and a shared monitor's DDC/CI input (macOS).",
    )
    parser.add_argument(
        "--config",
        "-c",
        help="Path to config.json (default: ./config.json or ~/.config/oink-ddc-sync/config.json)",
    )
    parser.add_argument(
        "--detect",
        action="store_true",
        help="Auto-detect displays (m1ddc), Oink layout profiles, and show common DDC input codes",
    )
    parser.add_argument(
        "--init",
        action="store_true",
        help="Run interactive setup wizard and write config.json",
    )
    parser.add_argument(
        "--list-layouts",
        action="store_true",
        help="List detected Oink layout profiles",
    )
    parser.add_argument(
        "--probe-once",
        action="store_true",
        help="Run one diagnostic monitor probe and print current Oink layout",
    )
    parser.add_argument(
        "--switch-now",
        type=int,
        metavar="CODE",
        help="Send a one-shot DDC input switch to CODE (e.g. 15=DP1, 16=DP2)",
    )
    parser.add_argument(
        "--validate",
        action="store_true",
        help="Validate configuration file and exit",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"oink-ddc-sync {__version__}",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.init:
        target = args.config or expand_path("~/.config/oink-ddc-sync/config.json")
        return cmd_init(target)

    cfg_path = resolve_config_path(args.config)
    if args.detect:
        cfg = load_config(cfg_path) if cfg_path and os.path.isfile(cfg_path) else copy.deepcopy(DEFAULT_CONFIG)
        return cmd_detect(cfg)

    if args.list_layouts:
        cfg = load_config(cfg_path) if cfg_path and os.path.isfile(cfg_path) else copy.deepcopy(DEFAULT_CONFIG)
        agent = find_oink_agent(cfg["macos"].get("oink_agent_path", ""))
        active, profiles = detect_oink_layouts(agent, cfg["macos"]["oink_profiles_dir"])
        if not profiles:
            print("No Oink layout profiles found.")
            return 1
        for p in profiles:
            mark = " (active)" if p["is_active"] else ""
            print(f"- {p['name']}{mark}")
        return 0

    if not cfg_path or not os.path.isfile(cfg_path):
        print(
            "ERROR: config.json not found.\n"
            "Run with --init to create one interactively, or pass --config /path/to/config.json.",
            file=sys.stderr,
        )
        return 1

    try:
        cfg = load_config(cfg_path)
    except Exception as exc:
        print(f"ERROR: failed to load {cfg_path}: {exc}", file=sys.stderr)
        return 1

    errors = validate_config(cfg)
    if errors:
        print(f"ERROR: invalid configuration in {cfg_path}:", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1

    if args.validate:
        print(f"OK: {cfg_path} is valid.")
        print(
            f"  layouts : mac={cfg['layouts']['mac']!r}, windows={cfg['layouts']['windows']!r}"
        )
        print(
            f"  inputs  : mac={cfg['inputs']['mac']}, windows={cfg['inputs']['windows']} "
            f"(control={cfg['inputs']['control']})"
        )
        print(
            f"  display : {cfg['macos']['display_selector'] or '(auto / first external)'}"
        )
        return 0

    daemon = MonitorSyncDaemon(cfg)

    if args.switch_now is not None:
        ok = daemon.switch_monitor_input(args.switch_now, "cli --switch-now")
        return 0 if ok else 1

    if args.probe_once:
        latest = get_latest_catalog_file(daemon.profiles_dir)
        active = read_active_profile(latest) if latest else None
        obs = daemon.probe_monitor_state()
        print(f"active_oink_layout : {active!r}")
        print(f"monitor_state      : {obs}")
        return 0

    daemon.run_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
