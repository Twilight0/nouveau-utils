#!/usr/bin/env python3
"""
Unit & Integration Test Suite for nouveau-utils:
  - nouveau-dynclockd.py (Governor state machine, 120Hz floor, PCIe self-healing, profiles, telemetry)
  - nouveau-ctrl         (P-state/VRAM parser, unprivileged snapshot reader, CLI status)
  - nouveau-tui          (AST/compile check, telemetry & P-state parsing)
"""
import ast
import importlib.machinery
import importlib.util
import os
import py_compile
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

SAMPLE_PSTATE = """03: core 50 MHz shader 101 MHz memory 324 MHz
07: core 202 MHz shader 405 MHz memory 324 MHz AC DC *
0f: core 590 MHz shader 1180 MHz memory 900 MHz
10: core 700 MHz shader 1400 MHz memory 900 MHz
AC: core 202 MHz shader 405 MHz memory 324 MHz
VRAM: 312 MiB / 3072 MiB used
"""

SAMPLE_CLIENTS = """             command  tgid dev master a   uid      magic
             Xorg      912   0   y    y     0          0
         cinnamon     1140   0   n    y  1000          0
          vkcube      4821   0   n    y  1000          0
"""

SAMPLE_DRM_STATE_120HZ = """crtc[0]: head-0
\tenable=1
\tactive=1
\tmode: "1920x1080": 120 396360 1920 1968 2000 2080 1080 1083 1088 1350 0x48 0x9
crtc[1]: head-1
\tenable=0
\tactive=0
"""

SAMPLE_DRM_STATE_60HZ = """crtc[0]: head-0
\tenable=1
\tactive=1
\tmode: "1920x1080": 60 133000 1920 1968 2000 2080 1080 1083 1088 1120 0x48 0x9
"""


def load_script_module(name, filename):
    path = os.path.join(REPO_ROOT, filename)
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class TestSyntaxAndArchitectureGuards(unittest.TestCase):
    """Verifies syntax, bytecode compilation, and regression invariants across all scripts."""

    def test_bytecode_compile_all_scripts(self):
        for script in ("nouveau_gpu.py", "nouveau-dynclockd.py", "nouveau-ctrl", "nouveau-tui"):
            path = os.path.join(REPO_ROOT, script)
            self.assertTrue(os.path.isfile(path), f"Missing {script}")
            with tempfile.NamedTemporaryFile(suffix=".pyc") as tmp:
                py_compile.compile(path, cfile=tmp.name, doraise=True)

    def test_no_card0_open_in_display_polling(self):
        """Regression test (v2.2.4): get_active_display_info must never open /dev/dri/card0."""
        path = os.path.join(REPO_ROOT, "nouveau-dynclockd.py")
        with open(path, "r", encoding="utf-8") as f:
            src = f.read()
        tree = ast.parse(src)
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == "get_active_display_info":
                calls = [
                    ast.unparse(sub.func)
                    for sub in ast.walk(node)
                    if isinstance(sub, ast.Call)
                ]
                self.assertNotIn("os.open", calls)
                self.assertNotIn("fcntl.ioctl", calls)

    def test_no_truthy_guard_on_current_hardware_state(self):
        """Regression test (v2.2.5): None from get_current_pstate() (post-S3 missing '*') must still call set_pstate()."""
        path = os.path.join(REPO_ROOT, "nouveau-dynclockd.py")
        with open(path, "r", encoding="utf-8") as f:
            src = f.read()
        self.assertNotIn("if current_hardware_state and current_hardware_state != target_state:", src)
        self.assertEqual(src.count("if current_hardware_state != target_state:"), 2)


class TestGovernorLogic(unittest.TestCase):
    """Tests nouveau-dynclockd.py functions using isolated temporary filesystems."""

    @classmethod
    def setUpClass(cls):
        cls.dyn = load_script_module("nouveau_dynclockd", "nouveau-dynclockd.py")

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="nouveau-utils-test.")
        self.dyn.config = dict(self.dyn.DEFAULT_CONFIG)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_default_interrupt_threshold_regression(self):
        """Regression test (v2.2.4): INTERRUPT_THRESHOLD must be >= 1000 to ignore 120Hz VBlank IRQs."""
        self.assertGreaterEqual(self.dyn.DEFAULT_CONFIG["INTERRUPT_THRESHOLD"], 1000)

    def test_desktop_client_classification(self):
        for desktop_app in ("Xorg", "Xwayland", "cinnamon", "kwin_wayland", "vivaldi-bin", "mpv", "csd-power"):
            self.assertTrue(self.dyn.is_desktop_client(desktop_app), f"{desktop_app} should be desktop client")
        for game_app in ("vkcube", "glmark2", "furmark", "csgo_linux64", "rpcs3"):
            self.assertFalse(self.dyn.is_desktop_client(game_app), f"{game_app} should NOT be desktop client")

    def test_load_config_and_profiles(self):
        cfg_file = os.path.join(self.tmpdir, "nouveau-dynclockd.conf")
        prof_dir = os.path.join(self.tmpdir, "nouveau-dynclockd.d")
        os.makedirs(prof_dir, exist_ok=True)

        with open(cfg_file, "w") as f:
            f.write(
                f"THROTTLE_TEMP=78\n"
                f"THROTTLE_HYST=6\n"
                f"POLL_INTERVAL=0.5\n"
                f"IDLE_STATE=03\n"
                f"BATTERY_CAP=false\n"
                f"DISPLAY_120HZ_FLOOR=true\n"
                f"ALLOW_OC_10=true\n"
                f"INTERRUPT_THRESHOLD=1200\n"
                f"PROFILES_DIR={prof_dir}\n"
            )
        with open(os.path.join(prof_dir, "custom.conf"), "w") as f:
            f.write("[apps]\nblender = 10\nsuperTuxKart = 0f\nmpv = 07\ninvalid_app = 99\n")

        with mock.patch.object(self.dyn, "CONFIG_PATH", cfg_file):
            cfg = self.dyn.load_config()
            self.assertEqual(cfg["THROTTLE_TEMP"], 78)
            self.assertEqual(cfg["THROTTLE_HYST"], 6)
            self.assertEqual(cfg["POLL_INTERVAL"], 0.5)
            self.assertFalse(cfg["BATTERY_CAP"])
            self.assertTrue(cfg["ALLOW_OC_10"])
            self.assertEqual(cfg["INTERRUPT_THRESHOLD"], 1200)
            self.assertEqual(self.dyn.app_profiles.get("blender"), "10")
            self.assertEqual(self.dyn.app_profiles.get("superTuxKart"), "0f")
            self.assertNotIn("invalid_app", self.dyn.app_profiles)

    def test_120hz_display_floor_and_debugfs_state_parsing(self):
        dpms_file = os.path.join(self.tmpdir, "dpms")
        state_file = os.path.join(self.tmpdir, "state")
        with open(dpms_file, "w") as f:
            f.write("On\n")
        with open(state_file, "w") as f:
            f.write(SAMPLE_DRM_STATE_120HZ)

        orig_exists = os.path.exists
        orig_open = open

        def fake_exists(p):
            if p == "/sys/kernel/debug/dri/0/state":
                return True
            return orig_exists(p)

        def fake_open(p, *args, **kwargs):
            if p == "/sys/kernel/debug/dri/0/state":
                return orig_open(state_file, *args, **kwargs)
            return orig_open(p, *args, **kwargs)

        with mock.patch.object(self.dyn.nouveau_gpu, "discover_nouveau_cards", return_value=[]), \
             mock.patch.object(self.dyn, "active_card", None), \
             mock.patch("os.listdir", return_value=[]), \
             mock.patch("glob.glob", return_value=[dpms_file]), \
             mock.patch("os.path.exists", side_effect=fake_exists), \
             mock.patch("builtins.open", side_effect=fake_open):
            clk, ref, active = self.dyn.get_active_display_info()
            self.assertTrue(active)
            self.assertEqual(ref, 120)
            self.assertEqual(clk, 396360)
            self.assertEqual(self.dyn.get_effective_idle_state((clk, ref, active)), "07")

        # Now test 60 Hz low pixel clock -> drops to 03
        with open(state_file, "w") as f:
            f.write(SAMPLE_DRM_STATE_60HZ)
        with mock.patch.object(self.dyn.nouveau_gpu, "discover_nouveau_cards", return_value=[]), \
             mock.patch.object(self.dyn, "active_card", None), \
             mock.patch("os.listdir", return_value=[]), \
             mock.patch("glob.glob", return_value=[dpms_file]), \
             mock.patch("os.path.exists", side_effect=fake_exists), \
             mock.patch("builtins.open", side_effect=fake_open):
            clk, ref, active = self.dyn.get_active_display_info()
            self.assertEqual(ref, 60)
            self.assertEqual(clk, 133000)
            self.assertEqual(self.dyn.get_effective_idle_state((clk, ref, active)), "03")

        # Now test DPMS Off at 120 Hz -> drops to 03
        self.assertEqual(self.dyn.get_effective_idle_state((396360, 120, False)), "03")

    def test_pcie_aspm_protection_and_live_bar_msi_self_healing(self):
        """Verifies PCIe link protection snapshot and live BAR/MSI/Command/0x704 self-healing."""
        pci_dir = os.path.join(self.tmpdir, "0000:01:00.0")
        link_dir = os.path.join(pci_dir, "link")
        os.makedirs(link_dir, exist_ok=True)

        for node in ("l1_aspm", "l0s_aspm", "clkpm"):
            with open(os.path.join(link_dir, node), "w") as f:
                f.write("1\n")

        res_file = os.path.join(pci_dir, "resource")
        with open(res_file, "w") as f:
            f.write(
                "0x00000000f0000000 0x00000000f1ffffff 0x0000000000040200\n"
                "0x00000000c0000000 0x00000000cfffffff 0x000000000014220c\n"
                "0x0000000000000000 0x0000000000000000 0x0000000000000000\n"
                "0x00000000d0000000 0x00000000d1ffffff 0x000000000014220c\n"
                "0x0000000000000000 0x0000000000000000 0x0000000000000000\n"
                "0x0000000000002000 0x000000000000207f 0x0000000000040101\n"
            )

        cfg_file = os.path.join(pci_dir, "config")
        cfg_buf = bytearray(2048)
        struct.pack_into("<H", cfg_buf, 0x04, 0x0407)
        struct.pack_into("<I", cfg_buf, 0x10, 0xF0000000)
        struct.pack_into("<HIIH", cfg_buf, 0x6A, 0x0081, 0xFEE07000, 0x00000000, 0x0021)
        with open(cfg_file, "wb") as f:
            f.write(cfg_buf)

        orig_exists = os.path.exists
        orig_open = open

        def redirect_pci(path):
            prefix = "/sys/bus/pci/devices/"
            if isinstance(path, str) and path.startswith(prefix):
                return os.path.join(self.tmpdir, path[len(prefix):])
            return path

        with mock.patch("os.path.exists", side_effect=lambda p: orig_exists(redirect_pci(p))), \
             mock.patch("builtins.open", side_effect=lambda p, *a, **kw: orig_open(redirect_pci(p), *a, **kw)):
            # Pass explicit BDF so the test is 100% host-hardware independent (passes on CI without Nouveau)
            self.dyn.init_pcie_link_protection(pci_bdf="0000:01:00.0")

            # Verify ASPM nodes were disabled ("0")
            for node in ("l1_aspm", "l0s_aspm", "clkpm"):
                with orig_open(os.path.join(link_dir, node), "r") as f:
                    self.assertEqual(f.read().strip(), "0")

            # Healthy config should NOT trigger heal
            self.assertFalse(self.dyn.check_and_heal_pcie_config())

            # Simulate PCIe hot reset wiping Command (0x04) and BAR0..BAR5 (0x10..0x24)
            wiped = bytearray(2048)
            with orig_open(cfg_file, "wb") as f:
                f.write(wiped)

            # Now check_and_heal_pcie_config() must detect and restore live!
            self.assertTrue(self.dyn.check_and_heal_pcie_config())

            with orig_open(cfg_file, "rb") as f:
                healed = f.read(2048)
            cmd = struct.unpack_from("<H", healed, 0x04)[0]
            bars = struct.unpack_from("<6I", healed, 0x10)
            msi_ctrl, msi_lo, msi_hi, msi_data = struct.unpack_from("<HIIH", healed, 0x6A)
            self.assertEqual(cmd, 0x0407)
            self.assertEqual(bars[0], 0xF0000000)
            self.assertEqual(bars[1], 0xC000000C)
            self.assertEqual(bars[3], 0xD000000C)
            self.assertEqual(bars[5], 0x00002001)
            self.assertEqual(msi_ctrl & 0x1, 1)
            self.assertEqual(msi_lo, 0xFEE07000)
            self.assertEqual(msi_data, 0x0021)
            self.assertEqual(healed[0x704], 0xFF)

    def test_telemetry_snapshots_and_manual_lock(self):
        snap_dir = os.path.join(self.tmpdir, "run_nouveau")
        pstate_node = os.path.join(self.tmpdir, "pstate")
        clients_node = os.path.join(self.tmpdir, "clients")
        with open(pstate_node, "w") as f:
            f.write(SAMPLE_PSTATE)
        with open(clients_node, "w") as f:
            f.write(SAMPLE_CLIENTS)

        with mock.patch.object(self.dyn, "SNAPSHOT_DIR", snap_dir), \
             mock.patch.object(self.dyn, "PSTATE_SNAPSHOT", os.path.join(snap_dir, "pstate")), \
             mock.patch.object(self.dyn, "CLIENTS_SNAPSHOT", os.path.join(snap_dir, "clients")), \
             mock.patch.object(self.dyn, "VRAM_SNAPSHOT", os.path.join(snap_dir, "vram")), \
             mock.patch.object(self.dyn, "STATUS_SNAPSHOT", os.path.join(snap_dir, "status")), \
             mock.patch.object(self.dyn, "MODE_PATH", os.path.join(snap_dir, "mode")), \
             mock.patch.object(self.dyn, "active_pstate_path", pstate_node), \
             mock.patch.object(self.dyn, "active_clients_path", clients_node):

            self.assertEqual(self.dyn.get_current_pstate(), "07")
            used_mib, total_mib = self.dyn.read_pstate_vram()
            self.assertEqual(used_mib, 312.0)
            self.assertEqual(total_mib, 3072)

            self.dyn.publish_runtime_telemetry({"mode": "auto", "active_pstate": "07"})
            self.assertTrue(os.path.isfile(os.path.join(snap_dir, "pstate")))
            self.assertTrue(os.path.isfile(os.path.join(snap_dir, "vram")))
            self.assertIsNone(self.dyn.read_manual_lock())

            with open(os.path.join(snap_dir, "mode"), "w") as f:
                f.write("locked:0f\n")
            self.assertEqual(self.dyn.read_manual_lock(), "0f")

    def test_uevent_power_scope_and_cached_display_state(self):
        """Event-driven uevent parsing, peripheral Device battery filtering, and cached dri/0/state reads."""
        # 1. Uevent subsystem parsing
        self.assertEqual(
            self.dyn.UeventMonitor.parse_uevent_subsystem(b"change@/devices/power_supply/ADP0\x00ACTION=change\x00SUBSYSTEM=power_supply\x00"),
            "power_supply",
        )
        self.assertEqual(
            self.dyn.UeventMonitor.parse_uevent_subsystem(b"change@/devices/drm/card0\x00SUBSYSTEM=drm\x00HOTPLUG=1\x00"),
            "drm",
        )
        self.assertIsNone(self.dyn.UeventMonitor.parse_uevent_subsystem(b""))

        # 2. Skip peripheral scope=Device batteries (e.g. DualSense/DualShock controller)
        ps_dir = os.path.join(self.tmpdir, "power_supply")
        ctrl_bat = os.path.join(ps_dir, "sony_controller_battery_00")
        os.makedirs(ctrl_bat)
        with open(os.path.join(ctrl_bat, "type"), "w") as f:
            f.write("Battery\n")
        with open(os.path.join(ctrl_bat, "scope"), "w") as f:
            f.write("Device\n")
        with open(os.path.join(ctrl_bat, "status"), "w") as f:
            f.write("Discharging\n")
        with mock.patch.object(self.dyn, "POWER_SUPPLY_BASE", ps_dir):
            self.assertEqual(self.dyn.get_power_source(), "AC")

        # 3. Cached display info skips reading /sys/kernel/debug/dri/0/state on steady-state ticks
        dpms_file = os.path.join(self.tmpdir, "dpms")
        with open(dpms_file, "w") as f:
            f.write("On\n")
        orig_open = open
        state_reads = []

        def spy_open(p, *a, **kw):
            if isinstance(p, str) and p.endswith("/state"):
                state_reads.append(p)
            return orig_open(p, *a, **kw)

        with mock.patch("glob.glob", return_value=[dpms_file]), \
             mock.patch("builtins.open", side_effect=spy_open):
            res = self.dyn.get_active_display_info(cached_info=(396360, 120, True), force_state_read=False)
            self.assertEqual(res, (396360, 120, True))
            self.assertEqual(state_reads, [])

        # 3b. Forced refresh picks up RandR mode switches (e.g. 60 Hz -> 120 Hz)
        state_file = os.path.join(self.tmpdir, "state")
        with open(state_file, "w") as f:
            f.write('crtc[0]: crtc-0\n\tactive=1\n\tmode: "1920x1080": 120 396360 1920 2000 2040 2120 1080 1083 1088 1111 0x48 0xa\n')
        with mock.patch("glob.glob", return_value=[dpms_file]), \
             mock.patch.object(self.dyn, "get_state_candidates", return_value=[state_file]):
            res = self.dyn.get_active_display_info(cached_info=(148500, 60, True), force_state_read=True)
            self.assertEqual(res, (396360, 120, True))

        # 4. Scoped get_monitored_app_ticks uses active_clients_path instead of scanning all /proc
        clients_file = os.path.join(self.tmpdir, "clients")
        with open(clients_file, "w") as f:
            f.write(SAMPLE_CLIENTS)
        with mock.patch.object(self.dyn, "active_clients_path", clients_file), \
             mock.patch.object(self.dyn, "read_pid_ticks", side_effect=lambda pid: 100 if pid == "912" else 50), \
             mock.patch("glob.glob", side_effect=AssertionError("must not scan all /proc when clients node exists")):
            self.assertEqual(self.dyn.get_monitored_app_ticks(), 150)


    def test_cstate_debugfs_parsing_load_selection_and_apply(self):
        """Parses kernel cstate debugfs, maps load with hysteresis, and writes safe cstate values."""
        dynclockd = self.dyn
        ng = dynclockd.nouveau_gpu

        # 1. Parse kernel cstate debugfs output (auto mode, active marked with '*')
        raw_auto = (
            "mode: auto\n"
            "pstate: 0f\n"
            "* cstate 2: core 590 MHz voltage 912.500 mV\n"
            "  cstate 1: core 550 MHz voltage 875.000 mV\n"
            "  cstate 0: core 500 MHz voltage 850.000 mV\n"
        )
        parsed = ng.parse_cstates_text(raw_auto)
        self.assertEqual(parsed["mode"], "auto")
        self.assertIsNone(parsed["requested"])
        self.assertEqual(parsed["pstate"], "0f")
        self.assertEqual(parsed["active_id"], 2)
        self.assertEqual([c["id"] for c in parsed["cstates"]], [0, 1, 2])
        self.assertEqual(parsed["cstates"][0]["core"], 500)
        self.assertAlmostEqual(parsed["cstates"][2]["voltage_mv"], 912.5)

        # Manual mode with requested id and unknown voltage
        raw_manual = (
            "mode: manual\n"
            "requested: 1\n"
            "pstate: 07\n"
            "* cstate 1: core 250 MHz voltage 875.000 mV\n"
            "  cstate 0: core 200 MHz voltage unknown\n"
        )
        parsed_manual = ng.parse_cstates_text(raw_manual)
        self.assertEqual(parsed_manual["mode"], "manual")
        self.assertEqual(parsed_manual["requested"], 1)
        self.assertEqual(parsed_manual["pstate"], "07")
        self.assertEqual(parsed_manual["active_id"], 1)
        self.assertEqual(parsed_manual["cstates"][0]["voltage_mv"], None)
        self.assertEqual(parsed_manual["cstates"][1]["core"], 250)

        # Empty / pstate none handling
        parsed_none = ng.parse_cstates_text("mode: auto\npstate: none\n")
        self.assertIsNone(parsed_none["pstate"])
        self.assertEqual(parsed_none["cstates"], [])

        # 2. Load mapping: low -> lowest id, mid -> intermediate, high -> auto
        dynclockd.config = dict(dynclockd.DEFAULT_CONFIG)
        # Real PPWR load must win over dedicated_3d estimate so intermediate
        # cstates are reachable and IRQ-detection flicker cannot toggle 0 <-> auto.
        self.assertEqual(dynclockd.cstate_load_percent(True, 12, True), 12.0)
        self.assertEqual(dynclockd.cstate_load_percent(True, None, False), 100.0)
        self.assertEqual(dynclockd.cstate_load_percent(False, None, True), 50.0)
        self.assertEqual(dynclockd.cstate_load_percent(False, None, False), 0.0)
        # Only GR and FB engines contribute when gpu_busy_detail is present; VDEC/CE/VENC are ignored
        self.assertEqual(
            dynclockd.hw_gr_fb_load(95, {"gr": 3, "fb": 2, "vdec": 95, "ce": 40, "venc": 80}),
            3.0,
        )
        self.assertEqual(
            dynclockd.hw_gr_fb_load(60, {"gr": 10, "fb": 60, "vdec": 0}),
            60.0,
        )
        self.assertEqual(
            dynclockd.cstate_load_percent(
                False, 90, True, {"gr": 2, "fb": 4, "vdec": 90, "venc": 50}
            ),
            4.0,
        )
        # 2b. Step-down delay holds low-load step-down for CSTATE_STEP_DOWN_DELAY seconds
        dynclockd._invalidate_cstate_cache()
        self.assertIsNone(dynclockd.choose_cstate_target(parsed, 0.0, now=100.0)[0])
        self.assertIsNone(dynclockd.choose_cstate_target(parsed, 0.0, now=101.5)[0])
        self.assertEqual(dynclockd.choose_cstate_target(parsed, 0.0, now=102.6)[0], "0")

        # Disable step-down delay for immediate threshold/hysteresis checks below
        dynclockd.config["CSTATE_STEP_DOWN_DELAY"] = 0.0
        self.assertEqual(dynclockd.choose_cstate_target(parsed, 0.0)[0], "0")
        self.assertEqual(dynclockd.choose_cstate_target(parsed, 40.0)[0], "1")
        write_high, meta_high = dynclockd.choose_cstate_target(parsed, 80.0)
        self.assertIsNone(write_high)  # already mode=auto, highest allowed selected by kernel
        self.assertEqual(meta_high["target"], "auto")

        # Manual mode above high threshold must restore kernel auto; matching manual id needs no write
        parsed_manual_0 = dict(parsed_manual)
        parsed_manual_0["requested"] = 0
        parsed_manual_0["active_id"] = 0
        self.assertEqual(dynclockd.choose_cstate_target(parsed_manual_0, 80.0)[0], "auto")
        self.assertIsNone(dynclockd.choose_cstate_target(parsed_manual_0, 0.0)[0])

        # 3. Hysteresis deadband prevents oscillation around boundaries
        dynclockd.config["CSTATE_HYSTERESIS"] = 5
        # Active index 1 at load 22: raw maps to 0, but deadband keeps 1 (manual requested=1 -> no write)
        parsed_idx1 = {
            "mode": "manual",
            "requested": 1,
            "pstate": "0f",
            "active_id": 1,
            "cstates": parsed["cstates"],
        }
        self.assertIsNone(dynclockd.choose_cstate_target(parsed_idx1, 22.0)[0])
        # Once load drops to 15, adjusted load crosses boundary and steps down to 0
        self.assertEqual(dynclockd.choose_cstate_target(parsed_idx1, 15.0)[0], "0")
        # Active index 0 at load 26 stays 0; at load 32 steps up to 1
        parsed_idx0 = {
            "mode": "manual",
            "requested": 0,
            "pstate": "0f",
            "active_id": 0,
            "cstates": parsed["cstates"],
        }
        self.assertIsNone(dynclockd.choose_cstate_target(parsed_idx0, 26.0)[0])
        self.assertEqual(dynclockd.choose_cstate_target(parsed_idx0, 32.0)[0], "1")

        # 4. apply_auto_cstate writes decimal id with newline to cstate debugfs
        cstate_node = os.path.join(self.tmpdir, "cstate")
        with open(cstate_node, "w") as f:
            f.write(raw_auto)
        orig_cstate_path = dynclockd.active_cstate_path
        orig_fail_cache = dynclockd._cstate_fail_cache
        try:
            dynclockd.active_cstate_path = cstate_node
            dynclockd._cstate_fail_cache = (None, 0.0)
            dynclockd._invalidate_cstate_cache()
            with mock.patch.object(dynclockd, "is_gpu_runtime_suspended", return_value=False):
                info = dynclockd.apply_auto_cstate(0.0, "0f", "test low load")
                self.assertIsNotNone(info)
                self.assertTrue(info["written"])
                with open(cstate_node, "r") as f:
                    self.assertEqual(f.read(), "0\n")

                # Manual-lock / mid-load case must select an intermediate cstate id
                raw_manual_mid = (
                    "mode: manual\n"
                    "requested: 0\n"
                    "pstate: 0f\n"
                    "* cstate 0: core 500 MHz voltage 850.000 mV\n"
                    "  cstate 1: core 550 MHz voltage 875.000 mV\n"
                    "  cstate 2: core 590 MHz voltage 912.500 mV\n"
                )
                with open(cstate_node, "w") as f:
                    f.write(raw_manual_mid)
                dynclockd._invalidate_cstate_cache()
                info_mid = dynclockd.apply_auto_cstate(40.0, "0f", "manual lock 0f")
                self.assertIsNotNone(info_mid)
                self.assertTrue(info_mid["written"])
                self.assertEqual(info_mid["target"], "1")
                with open(cstate_node, "r") as f:
                    self.assertEqual(f.read(), "1\n")
                status = dynclockd.build_cstate_status(info_mid)
                self.assertEqual(status["cstate_target"], "1")
                self.assertEqual(status["cstate_load_pct"], "40")

                # Disabled config must not touch debugfs
                with open(cstate_node, "w") as f:
                    f.write(raw_auto)
                dynclockd._invalidate_cstate_cache()
                dynclockd.config["CSTATE_AUTO"] = False
                self.assertIsNone(dynclockd.apply_auto_cstate(0.0, "0f"))
                with open(cstate_node, "r") as f:
                    self.assertEqual(f.read(), raw_auto)
                dynclockd.config["CSTATE_AUTO"] = True
        finally:
            dynclockd.active_cstate_path = orig_cstate_path
            dynclockd._cstate_fail_cache = orig_fail_cache
            dynclockd._invalidate_cstate_cache()

        # 5. Config parsing accepts new CSTATE_* keys
        cfg_file = os.path.join(self.tmpdir, "nouveau-dynclockd.conf")
        with open(cfg_file, "w") as f:
            f.write(
                "CSTATE_AUTO=false\n"
                "CSTATE_LOW_THRESHOLD=5\n"
                "CSTATE_HIGH_THRESHOLD=55\n"
                "CSTATE_HYSTERESIS=8\n"
                "CSTATE_STEP_DOWN_DELAY=4.0\n"
            )
        old_cfg_path = dynclockd.CONFIG_PATH
        try:
            dynclockd.CONFIG_PATH = cfg_file
            cfg = dynclockd.load_config()
            self.assertFalse(cfg["CSTATE_AUTO"])
            self.assertEqual(cfg["CSTATE_LOW_THRESHOLD"], 5)
            self.assertEqual(cfg["CSTATE_HIGH_THRESHOLD"], 55)
            self.assertEqual(cfg["CSTATE_HYSTERESIS"], 8)
            self.assertAlmostEqual(cfg["CSTATE_STEP_DOWN_DELAY"], 4.0)
        finally:
            dynclockd.CONFIG_PATH = old_cfg_path
            dynclockd.config = dict(dynclockd.DEFAULT_CONFIG)


class TestNouveauCtrlParser(unittest.TestCase):
    """Tests nouveau-ctrl P-state parser and CLI execution."""

    @classmethod
    def setUpClass(cls):
        cls.ctrl = load_script_module("nouveau_ctrl", "nouveau-ctrl")

    def test_parse_pstates_data(self):
        with mock.patch.object(self.ctrl, "read_privileged_file", return_value=SAMPLE_PSTATE):
            states, active_id, live_clock = self.ctrl.get_pstates_data()
            self.assertEqual(active_id, "07")
            self.assertIn("03", states)
            self.assertIn("07", states)
            self.assertIn("0f", states)
            self.assertIn("10", states)
            self.assertEqual(states["0f"]["core"], 590)
            self.assertEqual(states["0f"]["shader"], 1180)
            self.assertEqual(states["0f"]["memory"], 900)
            self.assertEqual(live_clock["core"], 202)
            self.assertEqual(live_clock["memory"], 324)

    def test_cli_help(self):
        res = subprocess.run(
            [sys.executable, os.path.join(REPO_ROOT, "nouveau-ctrl"), "--help"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        self.assertEqual(res.returncode, 0)
        self.assertIn("nouveau-ctrl", res.stdout)
        self.assertIn("recover", res.stdout)

    def test_recover_default_off_and_config_toggle(self):
        """Auto-recovery must default to OFF (dev-only opt-in) across script, CLI, and TUI."""
        # 1. Verify nouveau-recover script defaults AUTO_RECOVER=false and skips systemd/logind
        recover_path = os.path.join(REPO_ROOT, "nouveau-recover")
        with open(recover_path, "r", encoding="utf-8") as f:
            recover_text = f.read()
        recover_lines = [l.strip() for l in recover_text.splitlines()]
        self.assertIn("AUTO_RECOVER=false", recover_lines)
        self.assertNotIn("AUTO_RECOVER=true", recover_lines)
        self.assertIn("systemd-logind", recover_text)
        self.assertIn("pid in (1, me)", recover_text)

        # 2. Verify nouveau-ctrl and nouveau-tui config helpers default False and toggle cleanly
        tui = load_script_module("nouveau_tui", "nouveau-tui")
        with tempfile.TemporaryDirectory(prefix="nouveau-recover-test.") as tmpdir:
            conf = os.path.join(tmpdir, "nouveau-recover.conf")
            self.assertFalse(self.ctrl.get_auto_recover_enabled(conf))
            self.assertFalse(tui.get_auto_recover_enabled(conf))

            # Enable via ctrl helper
            self.assertTrue(self.ctrl.set_auto_recover_enabled(True, conf))
            self.assertTrue(self.ctrl.get_auto_recover_enabled(conf))
            self.assertTrue(tui.get_auto_recover_enabled(conf))

            # Preserve extra settings when toggling back off via TUI helper
            with open(conf, "a", encoding="utf-8") as f:
                f.write("COOLDOWN_SECS=45\n")
            self.assertTrue(tui.save_auto_recover_enabled(False, conf))
            self.assertFalse(self.ctrl.get_auto_recover_enabled(conf))
            self.assertFalse(tui.get_auto_recover_enabled(conf))
            with open(conf, "r", encoding="utf-8") as f:
                body = f.read()
            self.assertIn("COOLDOWN_SECS=45", body)
            self.assertIn("AUTO_RECOVER=false", body)

        # 3. Verify `nouveau-ctrl recover status` CLI works unprivileged
        res = subprocess.run(
            [sys.executable, os.path.join(REPO_ROOT, "nouveau-ctrl"), "recover", "status"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        self.assertEqual(res.returncode, 0)
        self.assertIn("Auto-Recover", res.stdout)

    def test_v241_busy_threshold_defaults_and_cli(self):
        """v2.4.1: BUSY_HIGH_THRESHOLD defaults to 75, UPCLOCK_3D_CONFIRM_POLLS=3, and nouveau-ctrl exposes set_busy_threshold / set_load_2d_state."""
        dyn = load_script_module("dynclockd_v241", "nouveau-dynclockd.py")
        self.assertEqual(dyn.DEFAULT_CONFIG["BUSY_HIGH_THRESHOLD"], 75)
        self.assertEqual(dyn.DEFAULT_CONFIG["UPCLOCK_3D_CONFIRM_POLLS"], 3)
        self.assertEqual(dyn.DEFAULT_CONFIG["LOAD_2D_STATE"], "07")

        for subcmd in ("--help", "set_busy_threshold --help", "set_load_2d_state --help"):
            res = subprocess.run(
                [sys.executable, os.path.join(REPO_ROOT, "nouveau-ctrl")] + subcmd.split(),
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(res.returncode, 0, res.stderr)

    def test_v250_fdinfo_sparkline_power_and_battery_cap(self):
        """v2.5.0: fdinfo per-client VRAM/GTT deduplication, fallback, sparklines, P_est, and battery 07 cap."""
        ctrl = load_script_module("ctrl_v250", "nouveau-ctrl")
        tui = load_script_module("tui_v250", "nouveau-tui")

        # 1. Power estimation & sparklines
        self.assertEqual(ctrl.estimate_power_watts("03"), 4.2)
        self.assertEqual(ctrl.estimate_power_watts("07"), 8.5)
        self.assertEqual(ctrl.estimate_power_watts("0a"), 19.5)
        self.assertEqual(ctrl.estimate_power_watts("0f"), 38.0)
        self.assertEqual(ctrl.estimate_power_watts("10"), 46.5)
        self.assertIsNone(ctrl.estimate_power_watts(None))

        spark = ctrl.render_sparkline([0, 25, 50, 75, 100], 0.0, 100.0, width=5)
        self.assertEqual(len(spark), 5)
        self.assertEqual(spark[0], " ")
        self.assertEqual(spark[-1], "█")
        self.assertEqual(tui.render_sparkline([0, 100], 0.0, 100.0, width=2), " █")

        # 2. fdinfo parsing + drm-client-id deduplication + fallback
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            fdinfo_dir = os.path.join(tmp, "1234", "fdinfo")
            os.makedirs(fdinfo_dir)
            sample_cid15 = (
                "drm-driver:\tnouveau\n"
                "drm-client-id:\t15\n"
                "drm-total-vram:\t2048 KiB\n"
                "drm-resident-vram:\t1024 KiB\n"
                "drm-total-gtt:\t4096 KiB\n"
            )
            # Duplicate fds for same drm-client-id must be deduplicated
            for fd in ("5", "6", "7"):
                with open(os.path.join(fdinfo_dir, fd), "w") as f:
                    f.write(sample_cid15)
            # Distinct client-id on same PID adds cleanly
            with open(os.path.join(fdinfo_dir, "8"), "w") as f:
                f.write(
                    "drm-driver:\tnouveau\n"
                    "drm-client-id:\t16\n"
                    "drm-total-vram:\t1 MiB\n"
                    "drm-resident-vram:\t1 MiB\n"
                    "drm-total-gtt:\t2 MiB\n"
                )
            res_ctrl = ctrl.get_pid_drm_fdinfo("1234", proc_root=tmp)
            res_tui = tui.get_pid_drm_fdinfo("1234", proc_root=tmp)
            self.assertIsNotNone(res_ctrl)
            self.assertAlmostEqual(res_ctrl["vram_mib"], 3.0, places=2)
            self.assertAlmostEqual(res_ctrl["resident_vram_mib"], 2.0, places=2)
            self.assertAlmostEqual(res_ctrl["gtt_mib"], 6.0, places=2)
            self.assertAlmostEqual(res_tui["vram_mib"], 3.0, places=2)

            # Fallback when kernel < 3.1.0 lacks drm-total-vram/gtt keys
            fdinfo_old = os.path.join(tmp, "9999", "fdinfo")
            os.makedirs(fdinfo_old)
            with open(os.path.join(fdinfo_old, "4"), "w") as f:
                f.write("drm-driver:\tnouveau\ndrm-client-id:\t20\n")
            self.assertIsNone(ctrl.get_pid_drm_fdinfo("9999", proc_root=tmp))
            self.assertIsNone(tui.get_pid_drm_fdinfo("9999", proc_root=tmp))

    def test_v260_skip_smm_fan_and_fast_vram_power_snapshot(self):
        """v2.6.0: dell_smm/i8k fan reads are skipped by default (avoiding SMM CPU freeze), opt-in via --smm-fan, and vram/power skip journalctl/sudo/sysfs when snapshots exist."""
        ctrl = load_script_module("ctrl_v260", "nouveau-ctrl")
        tui = load_script_module("tui_v260", "nouveau-tui")

        with tempfile.TemporaryDirectory() as tmp:
            gpu_hw = os.path.join(tmp, "gpu_hwmon")
            smm_hw = os.path.join(tmp, "smm_hwmon")
            os.makedirs(gpu_hw)
            os.makedirs(smm_hw)
            with open(os.path.join(gpu_hw, "name"), "w") as f:
                f.write("nouveau\n")
            with open(os.path.join(gpu_hw, "temp1_input"), "w") as f:
                f.write("49000\n")
            with open(os.path.join(smm_hw, "name"), "w") as f:
                f.write("dell_smm\n")
            smm_fan = os.path.join(smm_hw, "fan1_input")
            with open(smm_fan, "w") as f:
                f.write("3743\n")

            def fake_glob(pattern):
                if "card0" in pattern:
                    return [gpu_hw]
                if pattern == "/sys/class/hwmon/hwmon*/":
                    return [smm_hw]
                if "fan*_input" in pattern and smm_hw in pattern:
                    return [smm_fan]
                return []

            orig_read_sysfs = ctrl.read_sysfs
            read_paths = []

            def spy_read_sysfs(p):
                read_paths.append(p)
                return orig_read_sysfs(p)

            with mock.patch.object(ctrl.nouveau_gpu, "discover_nouveau_cards", return_value=[]), \
                 mock.patch("glob.glob", side_effect=fake_glob), \
                 mock.patch.object(ctrl, "read_sysfs", side_effect=spy_read_sysfs):
                hw = ctrl.get_hwmon_data(include_smm=False)
                self.assertEqual(hw["temp_c"], 49.0)
                self.assertNotIn("fan_rpm", hw)
                self.assertEqual(hw["fan_skipped_smm"], "dell_smm")
                self.assertNotIn(smm_fan, read_paths)

                hw_opt = ctrl.get_hwmon_data(include_smm=True)
                self.assertEqual(hw_opt["fan_rpm"], 3743)
                self.assertIn(smm_fan, read_paths)

            # Fast snapshot paths for get_vram_data and get_power_source (0 subprocess calls)
            snap_status = os.path.join(tmp, "status")
            with open(snap_status, "w") as f:
                f.write("power_source=AC\ngpu_busy_percent=12\n")
            self.assertEqual(ctrl.get_power_source(snapshot_path=snap_status), "AC")

            snap_vram = os.path.join(tmp, "vram")
            with open(snap_vram, "w") as f:
                f.write("used_mib=400.0\ntotal_mib=3072\nsource=pstate\n")

            orig_exists = os.path.exists
            orig_open = open
            orig_getmtime = os.path.getmtime

            def redir_path(p):
                if p == "/run/nouveau/status":
                    return snap_status
                if p == "/run/nouveau/vram":
                    return snap_vram
                if p == ctrl.PSTATE_CANDIDATES[0]:
                    return os.path.join(tmp, "missing_pstate")
                return p

            with mock.patch.object(ctrl.nouveau_gpu, "discover_nouveau_cards", return_value=[]), \
                 mock.patch.object(ctrl.nouveau_gpu, "card_debugfs_dirs", return_value=["/sys/kernel/debug/dri/0"]), \
                 mock.patch("os.path.exists", side_effect=lambda p: orig_exists(redir_path(p))), \
                 mock.patch("os.path.getmtime", side_effect=lambda p: orig_getmtime(redir_path(p))), \
                 mock.patch("builtins.open", side_effect=lambda p, *a, **kw: orig_open(redir_path(p), *a, **kw)), \
                 mock.patch("subprocess.run", side_effect=AssertionError("must not spawn subprocess when snapshot exists")) as _, \
                 mock.patch.object(ctrl, "read_privileged_file", return_value=None):
                v_ctrl = ctrl.get_vram_data()
                self.assertEqual(v_ctrl["used_mib"], 400.0)
                self.assertEqual(v_ctrl["total_mib"], 3072)
                self.assertEqual(v_ctrl["source"], "daemon")

            # Same guarantee for nouveau-tui get_telemetry skipping dell_smm
            with mock.patch.object(tui.nouveau_gpu, "discover_nouveau_cards", return_value=[]), \
                 mock.patch.object(tui, "_ACTIVE_CARD", None), \
                 mock.patch("glob.glob", side_effect=fake_glob), \
                 mock.patch.object(tui, "get_power_source", return_value="AC"), \
                 mock.patch.object(tui, "get_vram_data", return_value={"total_mib": 3072, "used_mib": 400.0, "source": "daemon"}), \
                 mock.patch.object(tui, "run_cmd", return_value="active"):
                tel = tui.get_telemetry(include_smm=False)
                self.assertIn("dell_smm SMM skipped", tel["fan"])
                tel_opt = tui.get_telemetry(include_smm=True)
                self.assertIn("3743 RPM", tel_opt["fan"])

    def test_first_pass_status_waits_for_daemon_mode_ack(self):
        """Regression: nouveau-ctrl status must not return stale pstate on first pass when daemon publishes mid-iteration."""
        import threading
        import time

        ctrl = load_script_module("ctrl_sync", "nouveau-ctrl")
        pstate_0f = SAMPLE_PSTATE.replace(
            "07: core 202 MHz shader 405 MHz memory 324 MHz AC DC *",
            "07: core 202 MHz shader 405 MHz memory 324 MHz",
        ).replace(
            "0f: core 590 MHz shader 1180 MHz memory 900 MHz",
            "0f: core 590 MHz shader 1180 MHz memory 900 MHz AC DC *",
        ).replace(
            "AC: core 202 MHz shader 405 MHz memory 324 MHz",
            "AC: core 590 MHz shader 1180 MHz memory 900 MHz",
        )

        with tempfile.TemporaryDirectory() as tmp:
            mode_path = os.path.join(tmp, "mode")
            pstate_snap = os.path.join(tmp, "pstate")
            status_snap = os.path.join(tmp, "status")

            # Initial state: daemon in auto @ 07
            with open(mode_path, "w") as f:
                f.write("auto\n")
            old_mode_ns = os.stat(mode_path).st_mtime_ns
            with open(pstate_snap, "w") as f:
                f.write(SAMPLE_PSTATE)
            with open(status_snap, "w") as f:
                f.write(f"mode=auto\nmode_mtime_ns={old_mode_ns}\nactive_pstate=07\n")

            # User writes locked:0f
            time.sleep(0.01)
            with open(mode_path, "w") as f:
                f.write("locked:0f\n")
            new_mode_ns = os.stat(mode_path).st_mtime_ns

            # Simulate mid-iteration race: daemon finishes OLD iteration AFTER mode write,
            # giving pstate_snap a newer mtime than mode_path while still containing 07!
            time.sleep(0.01)
            with open(pstate_snap, "w") as f:
                f.write(SAMPLE_PSTATE)
            with open(status_snap, "w") as f:
                f.write(f"mode=auto\nmode_mtime_ns={old_mode_ns}\nactive_pstate=07\n")

            self.assertFalse(
                ctrl.snapshot_is_synced(
                    mode_path=mode_path,
                    pstate_snap=pstate_snap,
                    status_snap=status_snap,
                    expected_mode="locked:0f",
                    mode_mtime_ns=new_mode_ns,
                )
            )

            # Backwards-compat daemon (no mode_mtime_ns field): must ALSO reject mismatched mode=auto
            with open(status_snap, "w") as f:
                f.write("mode=auto\nactive_pstate=07\n")
            self.assertFalse(
                ctrl.snapshot_is_synced(
                    mode_path=mode_path,
                    pstate_snap=pstate_snap,
                    status_snap=status_snap,
                    expected_mode="locked:0f",
                    mode_mtime_ns=new_mode_ns,
                )
            )

            # Restore mode_mtime_ns=old_mode_ns and simulate daemon applying 0f 60ms later
            with open(status_snap, "w") as f:
                f.write(f"mode=auto\nmode_mtime_ns={old_mode_ns}\nactive_pstate=07\n")

            def daemon_apply():
                time.sleep(0.06)
                with open(pstate_snap, "w") as f:
                    f.write(pstate_0f)
                with open(status_snap, "w") as f:
                    f.write(f"mode=locked:0f\nmode_mtime_ns={new_mode_ns}\nactive_pstate=0f\n")

            t = threading.Thread(target=daemon_apply)
            t.start()
            synced = ctrl.wait_for_pstate_sync(
                expected_mode="locked:0f",
                mode_mtime_ns=new_mode_ns,
                timeout=1.0,
                poll_interval=0.01,
                mode_path=mode_path,
                pstate_snap=pstate_snap,
                status_snap=status_snap,
            )
            t.join()
            self.assertTrue(synced)
            with open(pstate_snap, "r") as f:
                self.assertIn("0f: core 590 MHz shader 1180 MHz memory 900 MHz AC DC *", f.read())

    def test_cstep_range_parsing_in_ctrl_and_tui(self):
        """Regression test (nouveau-dkms#60): cstep min-max ranges must parse max clock, not min."""
        ctrl = load_script_module("ctrl_range", "nouveau-ctrl")
        tui = load_script_module("tui_range", "nouveau-tui")
        cstep_pstate = (
            "07: core 270 MHz shader 540 MHz memory 405 MHz\n"
            "0f: core 162-712 MHz shader 1250 MHz memory 324-1425 MHz AC DC *\n"
            "AC: core 625 MHz shader 1250 MHz memory 324 MHz\n"
        )
        with mock.patch.object(ctrl, "read_privileged_file", return_value=cstep_pstate):
            states, active_id, live = ctrl.get_pstates_data()
        self.assertEqual(active_id, "0f")
        self.assertEqual(states["0f"]["core"], 712)
        self.assertEqual(states["0f"]["core_min"], 162)
        self.assertEqual(states["0f"]["memory"], 1425)
        self.assertEqual(states["0f"]["memory_min"], 324)
        self.assertEqual(live["core"], 625)

        with mock.patch.object(tui, "read_debugfs_file", return_value=cstep_pstate):
            pstates, tui_active = tui.get_pstates()
        self.assertEqual(tui_active, "0f")
        p0f = [p for p in pstates if p["code"] == "0f"][0]
        self.assertEqual(p0f["core"], 712)
        self.assertEqual(p0f["mem"], 1425)

    def test_optimus_d3cold_runtime_suspended_detection(self):
        """Runtime-PM D3cold check must return True only when power/runtime_status == suspended."""
        dynclockd = load_script_module("dyn_d3cold", "nouveau-dynclockd.py")
        ctrl = load_script_module("ctrl_d3cold", "nouveau-ctrl")
        with tempfile.TemporaryDirectory() as tmp:
            pwr = os.path.join(tmp, "power")
            os.makedirs(pwr)
            st_file = os.path.join(pwr, "runtime_status")
            with open(st_file, "w") as f:
                f.write("suspended\n")
            self.assertTrue(dynclockd.is_gpu_runtime_suspended(pci_dev_dir=tmp))
            self.assertTrue(ctrl.is_gpu_runtime_suspended(sysfs_dir=tmp))

            with open(st_file, "w") as f:
                f.write("active\n")
            self.assertFalse(dynclockd.is_gpu_runtime_suspended(pci_dev_dir=tmp))
            self.assertFalse(ctrl.is_gpu_runtime_suspended(sysfs_dir=tmp))

    def test_unprivileged_sysfs_clock_telemetry_parsing(self):
        """Parses gpu_clock, gpu_clock_measured, gpu_pstate, gpu_busy_percent, gpu_busy_signals."""
        ctrl = load_script_module("ctrl_sysfs_clk", "nouveau-ctrl")
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "power"))
            with open(os.path.join(tmp, "power", "runtime_status"), "w") as f:
                f.write("active\n")
            with open(os.path.join(tmp, "gpu_clock"), "w") as f:
                f.write("gpc:590000 mem:900000\n")
            with open(os.path.join(tmp, "gpu_clock_measured"), "w") as f:
                f.write("gpc:589500 mem:900000\n")
            with open(os.path.join(tmp, "gpu_pstate"), "w") as f:
                f.write("0f\n")
            with open(os.path.join(tmp, "gpu_busy_percent"), "w") as f:
                f.write("42\n")
            with open(os.path.join(tmp, "gpu_busy_signals"), "w") as f:
                f.write("signals:0000000f gr:00000001 fb:00000002 vdec:00000004 ce:00000008\n")

            tel = ctrl.get_sysfs_clock_telemetry(sysfs_dir=tmp)
            self.assertFalse(tel["runtime_suspended"])
            self.assertEqual(tel["clock"], {"gpc": 590, "mem": 900})
            self.assertEqual(tel["clock_measured"], {"gpc": 589, "mem": 900})
            self.assertEqual(tel["pstate"], "0f")
            self.assertEqual(tel["busy_percent"], 42)
            self.assertIn("signals:0000000f", tel["busy_signals"])

            # Suspended GPU must short-circuit without reading clock nodes
            with open(os.path.join(tmp, "power", "runtime_status"), "w") as f:
                f.write("suspended\n")
            tel_susp = ctrl.get_sysfs_clock_telemetry(sysfs_dir=tmp)
            self.assertTrue(tel_susp["runtime_suspended"])
            self.assertNotIn("clock", tel_susp)

    def test_persistent_locked_state_config_and_override(self):
        """LOCKED_STATE in config acts as boot default lock; explicit 'auto' in MODE_PATH overrides."""
        dynclockd = load_script_module("dyn_persist", "nouveau-dynclockd.py")
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = os.path.join(tmp, "nouveau-dynclockd.conf")
            mode_file = os.path.join(tmp, "mode")
            with open(cfg_file, "w") as f:
                f.write("LOCKED_STATE=0f\n")

            orig_cfg_path = dynclockd.CONFIG_PATH
            orig_mode_path = dynclockd.MODE_PATH
            orig_cfg = dict(dynclockd.config)
            try:
                dynclockd.CONFIG_PATH = cfg_file
                dynclockd.MODE_PATH = mode_file
                dynclockd.load_config()
                self.assertEqual(dynclockd.config["LOCKED_STATE"], "0f")
                # MODE_PATH absent -> falls back to LOCKED_STATE
                self.assertEqual(dynclockd.read_manual_lock(), "0f")
                # Explicit 'auto' in MODE_PATH overrides LOCKED_STATE for current session
                with open(mode_file, "w") as f:
                    f.write("auto\n")
                self.assertIsNone(dynclockd.read_manual_lock())
            finally:
                dynclockd.CONFIG_PATH = orig_cfg_path
                dynclockd.MODE_PATH = orig_mode_path
                dynclockd.config = orig_cfg

    def test_kernel_dynclk_gov_coexistence_detection(self):
        """Detects NvDynClkGov via module config parameter and Maxwell 1 PCI device ID default."""
        dynclockd = load_script_module("dyn_kgov", "nouveau-dynclockd.py")
        with tempfile.TemporaryDirectory() as tmp:
            param_file = os.path.join(tmp, "config")
            pci_dir = os.path.join(tmp, "pci")
            os.makedirs(pci_dir)
            with open(os.path.join(pci_dir, "device"), "w") as f:
                f.write("0x0dcd\n")  # Fermi GF106M

            with open(param_file, "w") as f:
                f.write("NvFermiMemReclock=true\n")
            self.assertFalse(dynclockd.is_kernel_dynclk_gov_active(param_file, pci_dir))

            with open(param_file, "w") as f:
                f.write("NvFermiMemReclock=true,NvDynClkGov=true\n")
            self.assertTrue(dynclockd.is_kernel_dynclk_gov_active(param_file, pci_dir))

            # Maxwell 1 (GM107/GM108) defaults to NvDynClkGov=true unless explicitly disabled
            with open(os.path.join(pci_dir, "device"), "w") as f:
                f.write("0x139b\n")
            with open(param_file, "w") as f:
                f.write("NvFermiMemReclock=true\n")
            self.assertTrue(dynclockd.is_kernel_dynclk_gov_active(param_file, pci_dir))

            with open(param_file, "w") as f:
                f.write("NvDynClkGov=false\n")
            self.assertFalse(dynclockd.is_kernel_dynclk_gov_active(param_file, pci_dir))

class TestCardDiscoveryAndSelector(unittest.TestCase):
    """Tests muxless card1 autodetection, multi-GPU selector, i915 hwmon isolation, and dynamic GPU naming."""

    @classmethod
    def setUpClass(cls):
        cls.ng = load_script_module("nouveau_gpu_test", "nouveau_gpu.py")

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="nouveau-card-test.")
        self.drm_root = os.path.join(self.tmpdir, "drm")
        self.pci_root = os.path.join(self.tmpdir, "pci")
        self.drv_root = os.path.join(self.tmpdir, "drivers")
        self.debugfs_root = os.path.join(self.tmpdir, "debugfs_dri")
        self.pci_ids = os.path.join(self.tmpdir, "pci.ids")
        for d in (self.drm_root, self.pci_root, self.drv_root, self.debugfs_root):
            os.makedirs(d, exist_ok=True)
        with open(self.pci_ids, "w") as f:
            f.write(
                "10de  NVIDIA Corporation\n"
                "\t0dcd  GF106M [GeForce GT 555M]\n"
                "\t1050  GF119M [GeForce GT 520M]\n"
                "8086  Intel Corporation\n"
                "\t0116  2nd Generation Core Processor Family Integrated Graphics Controller\n"
            )
        self.ng._GPU_NAME_CACHE.clear()

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _make_card(self, card_name, bdf, driver_name, vendor, device, runtime_status="active", hwmon_name=None, temp_mc=None):
        drv_dir = os.path.join(self.drv_root, driver_name)
        os.makedirs(drv_dir, exist_ok=True)
        pci_dev = os.path.join(self.pci_root, bdf)
        os.makedirs(os.path.join(pci_dev, "power"), exist_ok=True)
        drv_link = os.path.join(pci_dev, "driver")
        if not os.path.lexists(drv_link):
            os.symlink(drv_dir, drv_link)
        with open(os.path.join(pci_dev, "vendor"), "w") as f:
            f.write(f"{vendor}\n")
        with open(os.path.join(pci_dev, "device"), "w") as f:
            f.write(f"{device}\n")
        with open(os.path.join(pci_dev, "power", "runtime_status"), "w") as f:
            f.write(f"{runtime_status}\n")
        if hwmon_name is not None:
            hw_dir = os.path.join(pci_dev, "hwmon", "hwmon0")
            os.makedirs(hw_dir, exist_ok=True)
            with open(os.path.join(hw_dir, "name"), "w") as f:
                f.write(f"{hwmon_name}\n")
            if temp_mc is not None:
                with open(os.path.join(hw_dir, "temp1_input"), "w") as f:
                    f.write(f"{temp_mc}\n")
        card_dir = os.path.join(self.drm_root, card_name)
        os.makedirs(card_dir, exist_ok=True)
        os.symlink(pci_dev, os.path.join(card_dir, "device"))
        return pci_dev

    def test_muxless_card1_autodetect_and_i915_hwmon_isolation(self):
        """ASUS K53SJ layout: card1=nouveau (0000:01:00.0), card2=i915 (0000:00:02.0), no card0/dri/0."""
        self._make_card("card1", "0000:01:00.0", "nouveau", "0x10de", "0x1050", hwmon_name="nouveau", temp_mc=54000)
        self._make_card("card2", "0000:00:02.0", "i915", "0x8086", "0x0116", hwmon_name="i915", temp_mc=39000)
        # Also create connector symlink card1-VGA-1 to ensure discovery ignores connectors
        os.makedirs(os.path.join(self.drm_root, "card1-VGA-1"), exist_ok=True)

        with mock.patch("subprocess.run", side_effect=FileNotFoundError("no lspci")):
            cards = self.ng.discover_nouveau_cards(
                drm_root=self.drm_root,
                pci_root=self.pci_root,
                pci_ids_paths=(self.pci_ids,),
            )
        self.assertEqual(len(cards), 1)
        c = cards[0]
        self.assertEqual(c.card, "card1")
        self.assertEqual(c.index, 1)
        self.assertEqual(c.bdf, "0000:01:00.0")
        self.assertIn("GF119M", c.label)
        self.assertIn("GT 520M", c.label)
        self.assertEqual(c.short_label, "GT 520M")

        # Debugfs candidates must target BDF and numeric minor 1 (never dri/0)
        pstates = self.ng.card_debugfs_candidates(c, "pstate", debugfs_root=self.debugfs_root)
        self.assertEqual(pstates[0], os.path.join(self.debugfs_root, "0000:01:00.0", "pstate"))
        self.assertEqual(pstates[1], os.path.join(self.debugfs_root, "1", "pstate"))
        self.assertNotIn(os.path.join(self.debugfs_root, "0", "pstate"), pstates)

        # Hwmon lookup must find card1 nouveau hwmon and never fall back to i915
        hw = self.ng.find_card_hwmon_dir(c, drm_root=self.drm_root)
        self.assertIsNotNone(hw)
        self.assertIn("card1", hw)

        # Even if only i915 exists on the host (no nouveau card), find_card_hwmon_dir(None) must reject i915
        i915_only_drm = os.path.join(self.tmpdir, "drm_i915_only")
        os.makedirs(os.path.join(i915_only_drm, "card0"), exist_ok=True)
        os.symlink(os.path.join(self.pci_root, "0000:00:02.0"), os.path.join(i915_only_drm, "card0", "device"))
        self.assertIsNone(self.ng.find_card_hwmon_dir(None, drm_root=i915_only_drm))

    def test_multi_gpu_card_selector_precedence_and_snapshot_isolation(self):
        """Multi-GPU selection via --card, NOUVEAU_CARD env, CARD= config, plus invalid card error."""
        self._make_card("card0", "0000:01:00.0", "nouveau", "0x10de", "0x0dcd", hwmon_name="nouveau", temp_mc=50000)
        self._make_card("card2", "0000:03:00.0", "nouveau", "0x10de", "0x1050", hwmon_name="nouveau", temp_mc=61000)

        with mock.patch("subprocess.run", side_effect=FileNotFoundError("no lspci")):
            cards = self.ng.discover_nouveau_cards(
                drm_root=self.drm_root,
                pci_root=self.pci_root,
                pci_ids_paths=(self.pci_ids,),
            )
        self.assertEqual([c.card for c in cards], ["card0", "card2"])

        cfg_file = os.path.join(self.tmpdir, "dynclockd.conf")
        with open(cfg_file, "w") as f:
            f.write("CARD=card2\n")

        # Default config CARD=card2 selects card2
        sel, _, err = self.ng.select_nouveau_card(cards=cards, env={}, config_path=cfg_file)
        self.assertIsNone(err)
        self.assertEqual(sel.card, "card2")

        # NOUVEAU_CARD env overrides config
        sel, _, err = self.ng.select_nouveau_card(cards=cards, env={"NOUVEAU_CARD": "01:00.0"}, config_path=cfg_file)
        self.assertIsNone(err)
        self.assertEqual(sel.card, "card0")

        # Explicit selector (short BDF or numeric index) overrides env
        sel, _, err = self.ng.select_nouveau_card(selector="2", cards=cards, env={"NOUVEAU_CARD": "card0"}, config_path=cfg_file)
        self.assertIsNone(err)
        self.assertEqual(sel.card, "card2")
        sel, _, err = self.ng.select_nouveau_card(selector="03:00.0", cards=cards, env={}, config_path=None)
        self.assertIsNone(err)
        self.assertEqual(sel.card, "card2")

        # Invalid explicit selector returns helpful error listing detected cards
        sel, _, err = self.ng.select_nouveau_card(selector="card9", cards=cards, env={}, config_path=None)
        self.assertIsNone(sel)
        self.assertIn("card0", err)
        self.assertIn("card2", err)

        # Snapshot matching isolates GPU #2 from GPU #1's /run/nouveau snapshot
        status_gpu0 = {"card": "card0", "pci_bdf": "0000:01:00.0", "mode": "auto"}
        self.assertTrue(self.ng.snapshot_matches_card(status_gpu0, cards[0]))
        self.assertFalse(self.ng.snapshot_matches_card(status_gpu0, cards[1]))
        # Legacy snapshot without card/pci_bdf still matches
        self.assertTrue(self.ng.snapshot_matches_card({"mode": "auto"}, cards[1]))

        # Stale snapshot detection (e.g. nouveau-dynclockd stopped, #57)
        snap_file = os.path.join(self.tmpdir, "status")
        with open(snap_file, "w") as f:
            f.write("card=card0\npci_bdf=0000:01:00.0\n")
        self.assertTrue(self.ng.is_snapshot_fresh(snap_file, max_age_sec=15.0))
        old_ts = os.path.getmtime(snap_file) - 60.0
        os.utime(snap_file, (old_ts, old_ts))
        self.assertFalse(self.ng.is_snapshot_fresh(snap_file, max_age_sec=15.0))
        self.assertFalse(self.ng.is_snapshot_fresh(os.path.join(self.tmpdir, "missing"), max_age_sec=15.0))

    def test_d3cold_suspended_card_skips_lspci_and_pcie_link(self):
        """D3cold-suspended Optimus dGPU must resolve name via pci.ids without spawning lspci or reading PCIe link."""
        pci_dev = self._make_card("card1", "0000:01:00.0", "nouveau", "0x10de", "0x1050", runtime_status="suspended")
        with open(os.path.join(pci_dev, "current_link_speed"), "w") as f:
            f.write("5.0 GT/s PCIe\n")
        with open(os.path.join(pci_dev, "current_link_width"), "w") as f:
            f.write("16\n")

        with mock.patch("subprocess.run", side_effect=AssertionError("must not invoke lspci on D3cold GPU")):
            cards = self.ng.discover_nouveau_cards(
                drm_root=self.drm_root,
                pci_root=self.pci_root,
                pci_ids_paths=(self.pci_ids,),
            )
        self.assertEqual(len(cards), 1)
        self.assertTrue(cards[0].runtime_suspended)
        self.assertIn("GT 520M", cards[0].label)
        self.assertEqual(self.ng.read_card_pcie_link(cards[0]), (None, None))

        # Active card reads PCIe link dynamically from its discovered PCI dir
        with open(os.path.join(pci_dev, "power", "runtime_status"), "w") as f:
            f.write("active\n")
        with open(os.path.join(pci_dev, "max_link_speed"), "w") as f:
            f.write("5.0 GT/s PCIe\n")
        with open(os.path.join(pci_dev, "max_link_width"), "w") as f:
            f.write("16\n")
        cur, mx = self.ng.read_card_pcie_link(cards[0])
        self.assertEqual(cur, "5.0 GT/s (Gen2) x16")
        self.assertEqual(mx, "5.0 GT/s (Gen2) x16")

    def test_dynclockd_card_config_and_status_tagging(self):
        """nouveau-dynclockd loads CARD= from config and tags /run/nouveau/status with card & pci_bdf."""
        dyn = load_script_module("dyn_card_cfg", "nouveau-dynclockd.py")
        cfg_file = os.path.join(self.tmpdir, "nouveau-dynclockd.conf")
        with open(cfg_file, "w") as f:
            f.write("CARD=0000:03:00.0\n")

        fake_card = self.ng.CardInfo(
            card="card2",
            index=2,
            bdf="0000:03:00.0",
            sysfs_dir=os.path.join(self.drm_root, "card2", "device"),
            pci_dir=os.path.join(self.pci_root, "0000:03:00.0"),
            label="NVIDIA GF119M [GeForce GT 520M] [10de:1050]",
            short_label="GT 520M",
        )
        snap_dir = os.path.join(self.tmpdir, "run_nouveau")
        with mock.patch.object(dyn, "CONFIG_PATH", cfg_file), \
             mock.patch.object(dyn, "SNAPSHOT_DIR", snap_dir), \
             mock.patch.object(dyn, "STATUS_SNAPSHOT", os.path.join(snap_dir, "status")), \
             mock.patch.object(dyn, "MODE_PATH", os.path.join(snap_dir, "mode")), \
             mock.patch.object(dyn.nouveau_gpu, "select_nouveau_card", return_value=(fake_card, [fake_card], None)):
            cfg = dyn.load_config()
            self.assertEqual(cfg["CARD"], "0000:03:00.0")
            self.assertEqual(dyn.active_card.card, "card2")
            dyn.publish_runtime_telemetry({"mode": "auto"}, runtime_suspended=True)

        status = self.ng.read_status_snapshot(os.path.join(snap_dir, "status"))
        self.assertEqual(status.get("card"), "card2")
        self.assertEqual(status.get("pci_bdf"), "0000:03:00.0")
        self.assertIn("GT 520M", status.get("gpu_name", ""))

    def test_nouveau_ctrl_cards_cli_and_flag(self):
        """nouveau-ctrl cards lists detected GPUs and --card rejects unknown cards cleanly."""
        ctrl = load_script_module("ctrl_cards_cli", "nouveau-ctrl")
        self._make_card("card1", "0000:01:00.0", "nouveau", "0x10de", "0x1050", hwmon_name="nouveau")
        with mock.patch("subprocess.run", side_effect=FileNotFoundError("no lspci")):
            cards = self.ng.discover_nouveau_cards(
                drm_root=self.drm_root,
                pci_root=self.pci_root,
                pci_ids_paths=(self.pci_ids,),
            )
        import io
        buf = io.StringIO()
        with mock.patch.object(ctrl, "get_detected_cards", return_value=cards), \
             mock.patch.object(ctrl, "get_selected_card", return_value=cards[0]), \
             mock.patch.object(ctrl, "read_status_snapshot", return_value={"card": "card1", "pci_bdf": "0000:01:00.0"}), \
             mock.patch("sys.stdout", buf):
            ctrl.cmd_cards(mock.MagicMock())
        out = buf.getvalue()
        self.assertIn("card1", out)
        self.assertIn("0000:01:00.0", out)
        self.assertIn("GT 520M", out)
        self.assertIn("governed by nouveau-dynclockd", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
