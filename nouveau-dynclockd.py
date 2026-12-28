#!/usr/bin/env python3
"""
nouveau-dynclockd — Dynamic GPU Frequency & P-State Governor for Nouveau Fermi (v2.8.0)
Efficient, event-driven detection using kernel DRM client tracking, hardware interrupt rates,
120 Hz display-aware idle floor clamping, per-application profiles, and PowerMizer hold-down hysteresis.

Features:
- Clamps idle floor to P-State 07 (202/324 MHz) when a high-refresh display (>135 MHz pixel clock,
  e.g. 1920x1080 @ 120 Hz) is active, eliminating display FIFO starvation and screen flicker.
  Drops to P-State 03 (50/324 MHz) only at 60 Hz or when display is DPMS blanked.
- Per-application profile drop-ins (/etc/nouveau-dynclockd.d/*.conf) to automatically scale
  games, emulators, and media players to designated performance states.
- Bidirectional manual override coordination (/run/nouveau/mode) with nouveau-ctrl and nouveau-tui:
  manual locks are respected while thermal protection remains fully active.
- Publishes world-readable snapshots (/run/nouveau/pstate, /run/nouveau/clients, /run/nouveau/vram,
  /run/nouveau/status) allowing non-root tools to monitor and control without sudo delays.
- Tracks GPU hardware interrupt rates (/proc/interrupts nvkm) for instant load detection.
- PowerMizer hold-down timers (8s on 0f -> 07, 5s on 07 -> idle) prevent rapid clock oscillation.
- Thermal protection: caps highest clock to P-State 07 when temperature exceeds threshold (default 80°C).
- Runtime configurable via /etc/nouveau-dynclockd.conf and SIGHUP.
"""
import ctypes
import errno
import glob
import os
import signal
import socket
import sys
import time

_script_dir = os.path.dirname(os.path.realpath(__file__))
if _script_dir and os.path.isdir(_script_dir) and _script_dir not in sys.path:
    sys.path.insert(0, _script_dir)
for _lib_dir in ("/usr/share/nouveau-utils", "/usr/local/share/nouveau-utils"):
    if os.path.isdir(_lib_dir) and _lib_dir not in sys.path:
        sys.path.append(_lib_dir)

import nouveau_gpu

CONFIG_PATH = "/etc/nouveau-dynclockd.conf"

POWER_SUPPLY_BASE = "/sys/class/power_supply"
SNAPSHOT_DIR = "/run/nouveau"
VRAM_SNAPSHOT = os.path.join(SNAPSHOT_DIR, "vram")
PSTATE_SNAPSHOT = os.path.join(SNAPSHOT_DIR, "pstate")
CLIENTS_SNAPSHOT = os.path.join(SNAPSHOT_DIR, "clients")
STATUS_SNAPSHOT = os.path.join(SNAPSHOT_DIR, "status")
MODE_PATH = os.path.join(SNAPSHOT_DIR, "mode")

GPUVA_CANDIDATES = [
    "/sys/kernel/debug/dri/0/gpuva",
    "/sys/kernel/debug/dri/128/gpuva",
]

PSTATE_CANDIDATES = [
    "/sys/kernel/debug/dri/0/pstate",
    "/sys/kernel/debug/dri/128/pstate",
]
CLIENTS_CANDIDATES = [
    "/sys/kernel/debug/dri/0/clients",
    "/sys/kernel/debug/dri/128/clients",
]
HWMON_TEMP_GLOB = "/sys/class/drm/card*/device/hwmon/hwmon*/temp1_input"

# Desktop compositors, browsers, IDEs, terminals, media players, GTK4/Qt6 desktop apps,
# and background daemons that hold /dev/dri open without needing 900 MHz DDR3 (0f).
# These scale smoothly between 03 (50/324 MHz) and 07 (202/324 MHz) with zero MCLK reclock.
DESKTOP_CLIENTS = {
    # Display servers & compositors
    "Xorg", "Xwayland", "kwin_wayland", "kwin_x11", "plasmashell", "kded6", "ksmserver",
    "gnome-shell", "mutter", "cinnamon", "muffin", "marco", "mate-panel", "xfwm4",
    "xfce4-panel", "sway", "wayfire", "Hyprland", "hyprland", "weston", "qtile",
    "openbox", "i3", "picom", "compton", "swayosd-server", "gamescope-wl",
    # Web browsers & Electron / WebKit / QtWebEngine processes
    "vivaldi", "vivaldi-bin", "firefox", "firefox-bin", "firefox-esr", "librewolf",
    "waterfox", "zen-bin", "chromium", "chrome", "google-chrome", "brave", "brave-bin",
    "opera", "thorium", "microsoft-edge", "electron", "WebKitWebProces", "WebKitGPUProces",
    "WPEWebProcess", "QtWebEngineProc", "RDD Process", "GPU Process", "Utility Process",
    # Communication & media desktop apps
    "discord", "vesktop", "slack", "spotify", "telegram-deskto", "signal-desktop",
    "thunderbird", "betterbird", "xconnect", "kdeconnectd",
    # IDEs & code editors
    "code", "code-oss", "codium", "cursor", "antigravity", "agy", "pycharm", "idea",
    "clion", "webstorm", "goland", "rustrover", "java", "jcef_helper", "zed", "zed-editor",
    # Terminals
    "wezterm-gui", "alacritty", "kitty", "foot", "ghostty", "ptyxis", "konsole",
    "gnome-terminal-", "xfce4-terminal", "tilix", "terminator", "guake", "yakuake",
    # File managers, desktop utilities & GTK4/Libadwaita apps
    "nemo", "nemo-desktop", "nautilus", "dolphin", "thunar", "pcmanfm", "pcmanfm-qt",
    "loupe", "eog", "gthumb", "gwenview", "okular", "evince", "papers", "pavucontrol",
    "blueman-manager", "blueman-applet", "nm-applet", " nm-connection-", "rofi", "wofi",
    "dunst", "polybar", "waybar", "conky", "plank", "dockx", "variety", " Nitrogen",
    # Video players & GStreamer / FFmpeg probes (PureVideo VP4 / 2D compositing runs at 07)
    "mpv", "vlc", "totem", "celluloid", "clapper", "showtime", "kodi", "kodi.bin",
    "kodi-x11", "kodi-wayland", "bino", "ffmpeg", "ffprobe", "gst-plugin-scan",
    "gst-launch-1.0",
    # Diagnostic, telemetry & background services
    "glxinfo", "eglinfo", "vainfo", "vdpauinfo", "vulkaninfo", "clinfo",
    "nvtop", "btop", "htop", "MissionCenter", "missioncenter", "resources",
    "gnome-system-mo", "nouveau-tui", "nouveau-ctrl", "python3", "ollama",
    "systemd-logind", "xdg-desktop-por",
}

DESKTOP_CLIENT_PREFIXES = (
    "csd-", "gsd-", "systemd", "xdg-", "dconf-", "wireplumber", "pipewire",
    "polkit", "gvfs", "at-spi", "ibus-", "fcitx", "cinnamon-", "gnome-",
    "plasma-", "kde", "xfce4-", "mate-", "lxqt-", "vivaldi", "firefox",
    "chrom", "brave", "electron", "webkit", "qtwebengine", "gst-",
    "nouveau-", "pycharm", "jetbrains",
)

# Explicit 3D benchmarks, games, emulators, and GPU compute runners that should
# scale to 0f without waiting for high CPU tick thresholds.
KNOWN_3D_APPS = {
    "glxgears", "es2gears", "vkcube", "vkcubepp", "eglgears", "furmark",
    "heaven", "valley", "superposition", "glmark2", " glmark2",
    "wine-preloader", "wine64-preloade", "wineserver", "proton", "reaper",
    "gamescope", "retroarch", "flycast", "pcsx2", "pcsx2-qt", "dolphin-emu",
    "rpcs3", "ppsspp", "PPSSPPQt", "PPSSPPSDL", "duckstation-qt", "cemu",
    "yuzu", "ryujinx", "citra", "citra-qt", "melonDS", "mupen64plus",
    "godot", "llama-cli", "llama-server", "llama-bench",
    "ollama_llama_se",
}

# Legacy fallback only (used on kernels without /sys/class/drm/card*/device/gpu_busy_percent)
MONITORED_APPS = {
    "cinnamon", "Xorg", "Xwayland", "qtile", "gnome-shell", "kwin_wayland", "mutter",
    "vivaldi", "vivaldi-bin", "firefox", "firefox-bin", "firefox-esr", "chromium", "chrome",
    "brave", "brave-bin", "code", "electron", "mpv", "vlc", "kodi", "kodi.bin",
    "pycharm", "java", "xdg-desktop-por",
}

DEFAULT_CONFIG = {
    "CARD": "auto",
    "THROTTLE_TEMP": 80,
    "THROTTLE_HYST": 5,
    "POLL_INTERVAL": 1.0,
    "LOAD_TICK_THRESHOLD": 40,
    "CLIENT_3D_TICK_THRESHOLD": 20,
    "UPCLOCK_3D_CONFIRM_POLLS": 3,
    "BUSY_LOW_THRESHOLD": 5,
    "BUSY_HIGH_THRESHOLD": 75,
    "LOAD_2D_STATE": "07",
    "CSTATE_AUTO": True,
    "CSTATE_LOW_THRESHOLD": 10,
    "CSTATE_HIGH_THRESHOLD": 70,
    "CSTATE_HYSTERESIS": 5,
    "CSTATE_STEP_DOWN_DELAY": 2.5,
    "HOLD_0F_SECONDS": 8,
    "HOLD_07_SECONDS": 5,
    "IDLE_STATE": "03",
    "BATTERY_CAP": True,
    "DISPLAY_120HZ_FLOOR": True,
    "ALLOW_OC_10": False,
    "INTERRUPT_THRESHOLD": 1000,
    "PROFILES_DIR": "/etc/nouveau-dynclockd.d",
    "LOCKED_STATE": "",
}

config = dict(DEFAULT_CONFIG)
config_mtime = 0
app_profiles = {}
prev_app_ticks = 0
prev_client_ticks = {}
prev_irq_count = 0
prev_irq_time = 0.0
active_card = None
active_pstate_path = None
active_cstate_path = None
active_clients_path = None
_cstate_fail_cache = (None, 0.0)
_cstate_step_down_cache = (None, 0.0)
_cstate_state_cache = None
CSTATE_FAIL_COOLDOWN = 15.0
thermal_throttled = False


def get_active_card(refresh=False):
    """Lazily resolves the target Nouveau CardInfo based on config['CARD'] / env."""
    global active_card, nouveau_pci_dev_dir, sysfs_telemetry_dir
    if not refresh and active_card is not None:
        return active_card
    selector = config.get("CARD", "auto")
    card, _, err = nouveau_gpu.select_nouveau_card(selector=selector, config_path=None)
    if err and selector and str(selector).strip().lower() != "auto":
        print(f"Warning: {err}", file=sys.stderr)
    active_card = card
    if card is not None:
        nouveau_pci_dev_dir = card.sysfs_dir
        sysfs_telemetry_dir = None
    return active_card


def get_pstate_candidates(card=None):
    c = card if card is not None else get_active_card()
    return nouveau_gpu.card_debugfs_candidates(c, "pstate")


def get_cstate_candidates(card=None):
    c = card if card is not None else get_active_card()
    return nouveau_gpu.card_debugfs_candidates(c, "cstate")


def get_clients_candidates(card=None):
    c = card if card is not None else get_active_card()
    return nouveau_gpu.card_debugfs_candidates(c, "clients")


def get_gpuva_candidates(card=None):
    c = card if card is not None else get_active_card()
    return nouveau_gpu.card_debugfs_candidates(c, "gpuva")


def get_state_candidates(card=None):
    c = card if card is not None else get_active_card()
    return nouveau_gpu.card_debugfs_candidates(c, "state")


def is_desktop_client(cmd_name):
    """Returns True if cmd_name is a known 2D desktop, browser, IDE, media, or system client."""
    if not cmd_name or cmd_name == "<unset>":
        return True
    if cmd_name in DESKTOP_CLIENTS:
        return True
    low = cmd_name.lower()
    if low in DESKTOP_CLIENTS or low.startswith(DESKTOP_CLIENT_PREFIXES):
        return True
    if low.endswith("-bin") and low[:-4] in DESKTOP_CLIENTS:
        return True
    return False


def load_app_profiles():
    """Loads custom per-application P-State overrides from /etc/nouveau-dynclockd.d/*.conf."""
    profiles = {
        "steam": "0f",
        "wine64-preloade": "0f",
        "wine-preloader": "0f",
        "wineserver": "0f",
        "proton": "0f",
        "glmark2": "0f",
        "mpv": "07",
        "vlc": "07",
        "kodi.bin": "07",
        "bino": "07",
        "godot": "0f",
    }
    pdir = config.get("PROFILES_DIR", "/etc/nouveau-dynclockd.d")
    if os.path.isdir(pdir):
        for fname in sorted(os.listdir(pdir)):
            if fname.endswith(".conf"):
                fpath = os.path.join(pdir, fname)
                try:
                    with open(fpath, "r") as f:
                        in_apps = False
                        for line in f:
                            line = line.strip()
                            if not line or line.startswith("#"):
                                continue
                            if line.startswith("[") and line.endswith("]"):
                                sec = line[1:-1].strip().lower()
                                in_apps = (sec == "apps")
                                continue
                            if in_apps and "=" in line:
                                app, st = line.split("=", 1)
                                app = app.strip()
                                st = st.strip().lower()
                                if st in ("03", "07", "08", "0a", "0f", "10"):
                                    profiles[app] = st
                except Exception:
                    pass
    return profiles


def load_config():
    global config, config_mtime, app_profiles
    new_cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_PATH):
        try:
            config_mtime = os.path.getmtime(CONFIG_PATH)
            with open(CONFIG_PATH, "r") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    if "=" in line:
                        k, v = line.split("=", 1)
                        k = k.strip().upper()
                        v = v.strip()
                        if k in (
                            "THROTTLE_TEMP",
                            "THROTTLE_HYST",
                            "LOAD_TICK_THRESHOLD",
                            "CLIENT_3D_TICK_THRESHOLD",
                            "UPCLOCK_3D_CONFIRM_POLLS",
                            "HOLD_0F_SECONDS",
                            "HOLD_07_SECONDS",
                            "INTERRUPT_THRESHOLD",
                            "BUSY_LOW_THRESHOLD",
                            "BUSY_HIGH_THRESHOLD",
                            "CSTATE_LOW_THRESHOLD",
                            "CSTATE_HIGH_THRESHOLD",
                            "CSTATE_HYSTERESIS",
                        ):
                            try:
                                new_cfg[k] = int(v)
                            except ValueError:
                                pass
                        elif k == "POLL_INTERVAL":
                            try:
                                new_cfg[k] = max(0.2, float(v))
                            except ValueError:
                                pass
                        elif k == "CSTATE_STEP_DOWN_DELAY":
                            try:
                                new_cfg[k] = max(0.0, float(v))
                            except ValueError:
                                pass
                        elif k == "IDLE_STATE":
                            if v in ("03", "07", "08"):
                                new_cfg[k] = v
                        elif k == "LOAD_2D_STATE":
                            if v in ("07", "0a", "0f"):
                                new_cfg[k] = v
                        elif k in (
                            "BATTERY_CAP",
                            "DISPLAY_120HZ_FLOOR",
                            "ALLOW_OC_10",
                            "CSTATE_AUTO",
                        ):
                            new_cfg[k] = v.lower() not in ("0", "false", "no", "off")
                        elif k == "CARD":
                            cv = v.strip().strip("\"'")
                            new_cfg[k] = cv if cv else "auto"
                        elif k == "PROFILES_DIR":
                            new_cfg[k] = v
                        elif k == "LOCKED_STATE":
                            lv = v.lower()
                            if lv in ("03", "07", "08", "0a", "0f", "10"):
                                new_cfg[k] = lv
                            elif lv in ("", "auto", "none", "off"):
                                new_cfg[k] = ""
        except Exception as e:
            print(f"Warning: Could not read {CONFIG_PATH}: {e}", file=sys.stderr)
    prev_card = config.get("CARD", "auto")
    config = new_cfg
    if new_cfg.get("CARD", "auto") != prev_card:
        get_active_card(refresh=True)
    app_profiles = load_app_profiles()
    return config


def check_config_reload():
    global config_mtime
    if os.path.exists(CONFIG_PATH):
        try:
            mtime = os.path.getmtime(CONFIG_PATH)
            if mtime > config_mtime:
                load_config()
                print(
                    f"[*] Configuration auto-reloaded from {CONFIG_PATH}: "
                    f"THROTTLE_TEMP={config['THROTTLE_TEMP']}°C, 120HZ_FLOOR={config['DISPLAY_120HZ_FLOOR']}, "
                    f"HOLD_0F={config['HOLD_0F_SECONDS']}s"
                )
                sys.stdout.flush()
        except Exception:
            pass


def handle_sighup(signum, frame):
    load_config()
    print(
        f"[*] SIGHUP received: Configuration reloaded: "
        f"THROTTLE_TEMP={config['THROTTLE_TEMP']}°C, IDLE_STATE={config['IDLE_STATE']}, "
        f"120HZ_FLOOR={config['DISPLAY_120HZ_FLOOR']}, BATTERY_CAP={config['BATTERY_CAP']}"
    )
    sys.stdout.flush()


def find_active_node(candidates):
    for p in candidates:
        if os.path.exists(p):
            return p
    return candidates[0]


def wait_for_pstate_node(timeout=15):
    """Wait for the debugfs pstate file to become available during early boot."""
    global active_pstate_path, active_cstate_path, active_clients_path
    start_time = time.time()
    while time.time() - start_time < timeout:
        card = get_active_card(refresh=True)
        for p in get_pstate_candidates(card):
            if os.path.exists(p):
                active_pstate_path = p
                active_clients_path = find_active_node(get_clients_candidates(card))
                active_cstate_path = None
                for cp in get_cstate_candidates(card):
                    if os.path.exists(cp):
                        active_cstate_path = cp
                        break
                return True
        time.sleep(0.5)
    return False


def get_current_pstate():
    """Reads the active hardware pstate from debugfs."""
    if not active_pstate_path:
        return None
    try:
        with open(active_pstate_path, "r") as f:
            for line in f:
                if "*" in line:
                    return line.split(":")[0].strip()
    except Exception:
        pass
    return None


def _invalidate_cstate_cache():
    """Drops cached cstate state and pending step-down tracking (suspend/resume, pstate change)."""
    global _cstate_state_cache, _cstate_step_down_cache
    _cstate_state_cache = None
    _cstate_step_down_cache = (None, 0.0)


def get_active_cstate_path():
    """Returns the existing debugfs cstate node for the active GPU, or None if unsupported."""
    global active_cstate_path
    if is_gpu_runtime_suspended():
        return None
    if active_cstate_path and os.path.exists(active_cstate_path):
        return active_cstate_path
    card = get_active_card()
    for p in get_cstate_candidates(card):
        if os.path.exists(p):
            active_cstate_path = p
            return p
    active_cstate_path = None
    return None


def read_cstate_state(path=None):
    """Reads and parses the current pstate's debugfs cstate table."""
    if is_gpu_runtime_suspended():
        _invalidate_cstate_cache()
        return None
    node = path if path is not None else get_active_cstate_path()
    if not node:
        return None
    try:
        with open(node, "r") as f:
            return nouveau_gpu.parse_cstates_text(f.read())
    except Exception:
        return None


def _cstate_bands():
    """Returns sanitized (low_threshold, high_threshold, hysteresis) load percentages."""
    try:
        low = float(config.get("CSTATE_LOW_THRESHOLD", 10))
    except (TypeError, ValueError):
        low = 10.0
    try:
        high = float(config.get("CSTATE_HIGH_THRESHOLD", 70))
    except (TypeError, ValueError):
        high = 70.0
    try:
        hyst = float(config.get("CSTATE_HYSTERESIS", 5))
    except (TypeError, ValueError):
        hyst = 5.0
    low = max(0.0, min(100.0, low))
    high = max(0.0, min(100.0, high))
    if high <= low:
        high = min(100.0, low + 1.0)
        if high <= low:
            low = max(0.0, high - 1.0)
    hyst = max(0.0, min(100.0, hyst))
    return low, high, hyst


def _cstate_index_for_load(load_pct, low, high, count):
    if count <= 1:
        return 0
    load = max(0.0, min(100.0, float(load_pct)))
    if load <= low:
        return 0
    if load >= high:
        return count - 1
    frac = (load - low) / (high - low)
    return min(count - 1, max(0, int(frac * (count - 1) + 0.5)))


def hw_gr_fb_load(hw_peak, hw_detail=None):
    """Returns max busyness (%) across GR and FB engines, ignoring video/copy engines.

    Falls back to hw_peak only when gpu_busy_detail exposes neither gr nor fb.
    """
    if isinstance(hw_detail, dict):
        vals = []
        for key in ("gr", "fb"):
            val = hw_detail.get(key)
            if val is not None:
                try:
                    vals.append(max(0.0, min(100.0, float(val))))
                except (TypeError, ValueError):
                    pass
        if vals:
            return max(vals)
    if hw_peak is not None:
        try:
            return max(0.0, min(100.0, float(hw_peak)))
        except (TypeError, ValueError):
            pass
    return None


def cstate_load_percent(dedicated_3d, hw_peak, browser_active, hw_detail=None):
    """Returns the load percentage used for cstate selection.

    Uses only the hardware GR (3D/graphics) and FB (framebuffer/memory) engine
    busyness from gpu_busy_detail, so video encode/decode or copy activity
    does not force the graphics cstate up unnecessarily. Falls back to hw_peak
    when GR/FB detail is unavailable, then to the coarse 3D/browser estimate
    only when the kernel exposes no PPWR busyness at all.
    """
    gr_fb = hw_gr_fb_load(hw_peak, hw_detail)
    if gr_fb is not None:
        return gr_fb
    if dedicated_3d:
        return 100.0
    if browser_active:
        return 50.0
    return 0.0


def choose_cstate_target(parsed, load_pct, now=None):
    """
    Chooses the load-dependent cstate action for the current pstate.

    At/below CSTATE_LOW_THRESHOLD selects the lowest cstate; at/above
    CSTATE_HIGH_THRESHOLD selects "auto" (kernel's highest allowed cstate);
    between them linearly maps load across the available cstates.
    CSTATE_HYSTERESIS forms a deadband around the current active cstate.
    Step-ups apply immediately; step-downs wait until low load has persisted
    for CSTATE_STEP_DOWN_DELAY seconds (default 2.5 s).

    Returns (write_value_or_None, info_dict). write_value is None when the
    kernel state already matches the desired cstate.
    """
    global _cstate_step_down_cache
    if not parsed:
        return None, None
    cstates = parsed.get("cstates") or []
    mode = parsed.get("mode")
    active_id = parsed.get("active_id")
    requested = parsed.get("requested")
    load = max(0.0, min(100.0, float(load_pct)))
    if not cstates:
        return None, {
            "mode": mode,
            "requested": requested,
            "active": active_id,
            "target": None,
            "load": load,
        }

    low, high, hyst = _cstate_bands()
    count = len(cstates)
    id_to_idx = {c["id"]: i for i, c in enumerate(cstates)}
    current_idx = id_to_idx.get(active_id)
    if current_idx is None and mode == "manual":
        current_idx = id_to_idx.get(requested)

    desired_idx = _cstate_index_for_load(load, low, high, count)
    if current_idx is not None and hyst > 0 and desired_idx != current_idx:
        if desired_idx > current_idx:
            adjusted = _cstate_index_for_load(max(0.0, load - hyst), low, high, count)
            desired_idx = max(current_idx, adjusted)
        else:
            adjusted = _cstate_index_for_load(min(100.0, load + hyst), low, high, count)
            desired_idx = min(current_idx, adjusted)

    # Step-ups are immediate; step-downs require sustained low load.
    now_ts = time.monotonic() if now is None else float(now)
    try:
        delay = max(0.0, float(config.get("CSTATE_STEP_DOWN_DELAY", 2.5)))
    except (TypeError, ValueError):
        delay = 2.5
    if current_idx is not None and desired_idx < current_idx:
        step_key = (
            parsed.get("pstate"),
            active_id,
            requested,
            current_idx,
            desired_idx,
        )
        if delay > 0.0:
            prev_key, since = _cstate_step_down_cache
            if prev_key != step_key:
                _cstate_step_down_cache = (step_key, now_ts)
                desired_idx = current_idx
            elif (now_ts - since) < delay:
                desired_idx = current_idx
            else:
                _cstate_step_down_cache = (None, 0.0)
        else:
            _cstate_step_down_cache = (None, 0.0)
    else:
        _cstate_step_down_cache = (None, 0.0)

    target_id = cstates[desired_idx]["id"]
    target = "auto" if desired_idx == count - 1 else str(target_id)
    meta = {
        "mode": mode,
        "requested": requested,
        "active": active_id,
        "target": target,
        "target_id": target_id,
        "target_index": desired_idx,
        "load": load,
    }

    if mode is None:
        return None, meta
    if target == "auto":
        return ("auto" if mode == "manual" else None), meta

    target_int = int(target)
    if mode == "manual" and requested == target_int:
        return None, meta
    if mode == "auto" and current_idx is not None and desired_idx == current_idx:
        return None, meta
    return target, meta


def _update_cached_cstate_after_write(parsed, write_val):
    """Updates the cached cstate table for a successful debugfs write without re-reading it."""
    cstates = parsed.get("cstates") or []
    if not cstates:
        return
    if write_val == "auto":
        target_id = cstates[-1]["id"]
        parsed["mode"] = "auto"
        parsed["requested"] = None
        parsed["active_id"] = target_id
    else:
        target_id = int(write_val)
        parsed["mode"] = "manual"
        parsed["requested"] = target_id
        parsed["active_id"] = target_id
    for entry in cstates:
        entry["active"] = entry.get("id") == target_id


def apply_auto_cstate(load_pct, pstate=None, reason=None):
    """
    Applies load-based cstate selection via debugfs for the active pstate.
    Never touches the cstate debugfs node while the GPU is runtime-suspended.
    The cstate table is cached so steady-state polling does not keep opening
    the node (which would refresh the driver's 5 s runtime-PM autosuspend timer).
    Returns metadata dict when cstate debugfs is available, else None.
    """
    global _cstate_fail_cache, _cstate_state_cache
    if not config.get("CSTATE_AUTO", True):
        return None
    if is_gpu_runtime_suspended():
        _invalidate_cstate_cache()
        return None
    path = get_active_cstate_path()
    if not path:
        return None
    parsed = None
    cached = _cstate_state_cache
    if cached is not None and cached[0] == path:
        cached_parsed = cached[1]
        cached_pstate = cached_parsed.get("pstate")
        if pstate is None or cached_pstate is None or str(pstate).lower() == str(cached_pstate).lower():
            parsed = cached_parsed
        else:
            _invalidate_cstate_cache()
    if parsed is None:
        parsed = read_cstate_state(path)
        if not parsed or parsed.get("pstate") is None:
            return None
        _cstate_state_cache = (path, parsed)
    pstate_label = pstate if pstate is not None else parsed.get("pstate")
    now = time.monotonic()
    write_val, meta = choose_cstate_target(parsed, load_pct, now=now)
    if meta is None:
        return None
    meta["pstate"] = pstate_label
    meta["written"] = False
    if write_val is not None:
        fail_key = (pstate_label, write_val)
        if _cstate_fail_cache[0] == fail_key and (now - _cstate_fail_cache[1]) < CSTATE_FAIL_COOLDOWN:
            meta["target"] = "auto"
            meta["cooldown"] = True
            return meta
        try:
            with open(path, "w") as f:
                f.write(f"{write_val}\n")
            _cstate_fail_cache = (None, 0.0)
            meta["written"] = True
            _update_cached_cstate_after_write(parsed, write_val)
            meta["mode"] = parsed.get("mode")
            meta["requested"] = parsed.get("requested")
            meta["active"] = parsed.get("active_id")
            detail = f": {reason}" if reason else ""
            print(
                f"Changed GPU cstate to: {write_val} "
                f"(load {meta['load']:.0f}%, pstate {pstate_label}{detail})"
            )
            sys.stdout.flush()
        except Exception as e:
            _cstate_fail_cache = (fail_key, now)
            meta["error"] = str(e)
            print(f"Failed to set cstate to {write_val} in pstate {pstate_label}: {e}", file=sys.stderr)
            sys.stderr.flush()
            if getattr(e, "errno", None) == errno.EINVAL:
                meta["einval"] = True
                try:
                    with open(path, "w") as f:
                        f.write("auto\n")
                    _update_cached_cstate_after_write(parsed, "auto")
                    meta["mode"] = parsed.get("mode")
                    meta["requested"] = parsed.get("requested")
                    meta["active"] = parsed.get("active_id")
                    meta["target"] = "auto"
                    meta["written"] = True
                    meta["fallback"] = "auto"
                    print(
                        f"Fallback GPU cstate to: auto (invalid cstate {write_val} "
                        f"in pstate {pstate_label})"
                    )
                    sys.stdout.flush()
                except Exception as fe:
                    meta["fallback_error"] = str(fe)
                    print(
                        f"Failed to fallback cstate to auto in pstate {pstate_label}: {fe}",
                        file=sys.stderr,
                    )
                    sys.stderr.flush()
    return meta


def build_cstate_status(cstate_info):
    """Builds /run/nouveau/status telemetry fields from apply_auto_cstate() metadata."""
    if not cstate_info:
        return {}
    requested = cstate_info.get("requested")
    active = cstate_info.get("active")
    return {
        "cstate_mode": cstate_info.get("mode") or "N/A",
        "cstate_requested": requested if requested is not None else "auto",
        "cstate_active": active if active is not None else "N/A",
        "cstate_target": cstate_info.get("target") or "N/A",
        "cstate_load_pct": f"{cstate_info.get('load', 0.0):.0f}",
    }


def get_gpu_temp(card=None):
    """Reads real-time GPU core temperature in degrees Celsius (strictly Nouveau hwmon)."""
    c = card if card is not None else get_active_card()
    hwmon_dir = nouveau_gpu.find_card_hwmon_dir(c)
    if not hwmon_dir:
        return None
    val = nouveau_gpu.read_sysfs(os.path.join(hwmon_dir, "temp1_input"))
    if val and val.isdigit():
        return float(val) / 1000.0
    return None


class UeventMonitor:
    """Non-blocking netlink KOBJECT_UEVENT listener for power_supply and drm events."""

    def __init__(self):
        self.sock = None
        self.active = False
        try:
            proto = getattr(socket, "NETLINK_KOBJECT_UEVENT", 15)
            sock = socket.socket(socket.AF_NETLINK, socket.SOCK_DGRAM, proto)
            sock.setblocking(False)
            sock.bind((0, 1))
            self.sock = sock
            self.active = True
        except Exception:
            self.sock = None
            self.active = False

    @staticmethod
    def parse_uevent_subsystem(payload):
        """Extract SUBSYSTEM value from a null-delimited kernel uevent payload."""
        if not payload:
            return None
        try:
            text = payload.decode("utf-8", errors="ignore") if isinstance(payload, (bytes, bytearray)) else str(payload)
            for token in text.split("\x00"):
                if token.startswith("SUBSYSTEM="):
                    return token.split("=", 1)[1].strip()
        except Exception:
            pass
        return None

    def poll_subsystems(self):
        """Drain all pending uevents without blocking and return the set of subsystems seen."""
        seen = set()
        if not self.sock:
            return seen
        while True:
            try:
                data = self.sock.recv(4096)
                if not data:
                    break
                sub = self.parse_uevent_subsystem(data)
                if sub:
                    seen.add(sub)
            except (BlockingIOError, InterruptedError):
                break
            except Exception:
                break
        return seen


def get_power_source():
    """Returns 'AC', 'BAT', or 'UNKNOWN' from /sys/class/power_supply/ (skipping peripheral Device batteries)."""
    try:
        if not os.path.isdir(POWER_SUPPLY_BASE):
            return "UNKNOWN"
        ac_online = None
        bat_status = None
        for name in os.listdir(POWER_SUPPLY_BASE):
            node = os.path.join(POWER_SUPPLY_BASE, name)
            # Ignore peripheral batteries (e.g. Bluetooth game controllers, mice)
            try:
                scope_path = os.path.join(node, "scope")
                if os.path.exists(scope_path):
                    with open(scope_path, "r") as f:
                        if f.read().strip().lower() == "device":
                            continue
            except Exception:
                pass
            ptype = ""
            try:
                with open(os.path.join(node, "type"), "r") as f:
                    ptype = f.read().strip()
            except Exception:
                pass
            upper = name.upper()
            if upper.startswith(("ADP", "AC")) or ptype == "Mains":
                try:
                    with open(os.path.join(node, "online"), "r") as f:
                        ac_online = (f.read().strip() == "1")
                except Exception:
                    pass
            if upper.startswith("BAT") or ptype == "Battery":
                try:
                    with open(os.path.join(node, "status"), "r") as f:
                        bat_status = f.read().strip()
                except Exception:
                    pass
        if ac_online is True:
            return "AC"
        if ac_online is False:
            return "BAT"
        if bat_status == "Discharging":
            return "BAT"
        if bat_status in ("Charging", "Full", "Not charging"):
            return "AC"
        return "AC" if bat_status is None else "UNKNOWN"
    except Exception:
        return "UNKNOWN"


def get_active_display_info(cached_info=None, force_state_read=True):
    """
    Queries active DRM CRTC modes and connector DPMS states.
    Returns (max_clock_khz, max_refresh_hz, is_display_active).
    When cached_info is provided and force_state_read is False, reuses the cached
    mode/refresh unless DPMS transitioned Off -> On, avoiding per-second reads of
    /sys/kernel/debug/dri/0/state (which acquire drm_modeset_lock_all in the kernel).
    """
    max_clock_khz = 0
    max_refresh_hz = 0
    display_active = False

    # Check DPMS status across the active Nouveau card's connectors (lockless sysfs, ~0.3ms)
    card = get_active_card()
    card_name = card.card if card else "card0"
    for p in glob.glob(f"/sys/class/drm/{card_name}-*/dpms"):
        try:
            with open(p, "r") as f:
                if f.read().strip() == "On":
                    display_active = True
                    break
        except Exception:
            pass

    if (
        not force_state_read
        and cached_info is not None
        and not (display_active and not cached_info[2])
        and (not display_active or cached_info[0] > 0)
    ):
        return cached_info[0], cached_info[1], display_active

    # Query active CRTC modes from kernel DRM atomic state in debugfs.
    # IMPORTANT: Do NOT call os.open('/dev/dri/cardN') in a polling loop!
    # Every open()/close() on the Nouveau DRM fd invokes nouveau_drm_open() ->
    # nouveau_vmm_init() -> g84_bar_flush(), allocating and tearing down
    # full GPU page tables and hammering BAR1 on every poll tick.
    for state_path in get_state_candidates(card):
        if not os.path.exists(state_path):
            continue
        try:
            crtc_active = False
            with open(state_path, "r") as f:
                for line in f:
                    s = line.strip()
                    if s.startswith("crtc["):
                        crtc_active = False
                    elif s.startswith("active="):
                        crtc_active = (s.split("=", 1)[1].strip() == "1")
                    elif crtc_active and s.startswith("mode:"):
                        # Format: mode: "1920x1080": 60 148500 1920 ...
                        parts = s.split(":")
                        if len(parts) >= 3:
                            nums = parts[2].split()
                            if len(nums) >= 2 and nums[0].isdigit() and nums[1].isdigit():
                                ref = int(nums[0])
                                clk = int(nums[1])
                                if clk > max_clock_khz:
                                    max_clock_khz = clk
                                if ref > max_refresh_hz:
                                    max_refresh_hz = ref
            if max_clock_khz > 0:
                break
        except Exception:
            pass

    return max_clock_khz, max_refresh_hz, display_active


_SAVED_PCI_STATE = None


def init_pcie_link_protection(pci_bdf=None):
    """
    Disables PCIe ASPM L0s/L1 on the discovered Nouveau GPU link so
    Root Port ASPM transitions cannot collide with GPU clock/link state changes,
    and snapshots valid BAR/MSI registers for instant self-healing if a bus reset occurs.
    """
    global _SAVED_PCI_STATE
    import struct

    card = get_active_card() if pci_bdf is None else None
    bdf = pci_bdf or (card.bdf if card else None)
    if not bdf:
        return
    if card is not None and nouveau_gpu.is_card_runtime_suspended(card):
        return

    for aspm_node in (
        f"/sys/bus/pci/devices/{bdf}/link/l1_aspm",
        f"/sys/bus/pci/devices/{bdf}/link/l0s_aspm",
        f"/sys/bus/pci/devices/{bdf}/link/clkpm",
    ):
        if os.path.exists(aspm_node):
            try:
                with open(aspm_node, "w") as f:
                    f.write("0\n")
            except Exception:
                pass

    cfg_path = f"/sys/bus/pci/devices/{bdf}/config"
    res_path = f"/sys/bus/pci/devices/{bdf}/resource"
    if not os.path.exists(cfg_path) or not os.path.exists(res_path):
        return

    try:
        # Parse kernel resource table for authoritative BAR base addresses
        bars = [0] * 6
        with open(res_path, "r") as f:
            lines = [l.strip().split() for l in f.readlines()[:6]]
        for idx, parts in enumerate(lines):
            if len(parts) >= 3:
                start = int(parts[0], 16)
                flags = int(parts[2], 16)
                if start != 0:
                    if flags & 0x1:  # I/O BAR
                        bars[idx] = (start & 0xFFFFFFFC) | 0x1
                    else:
                        bars[idx] = (start & 0xFFFFFFF0) | (flags & 0xF)

        with open(cfg_path, "rb") as f:
            cfg = f.read(256)
        if len(cfg) >= 0x78:
            msi_ctrl, msi_addr_lo, msi_addr_hi, msi_data = struct.unpack_from("<HIIH", cfg, 0x6A)
            # Fallback if MSI was not yet populated in config
            if msi_addr_lo == 0:
                msi_addr_lo = 0xFEE07000
                msi_data = 0x0021
                msi_ctrl |= 0x0001
            _SAVED_PCI_STATE = {
                "bdf": bdf,
                "bars": bars,
                "msi_ctrl": msi_ctrl | 0x0001,
                "msi_addr_lo": msi_addr_lo,
                "msi_addr_hi": msi_addr_hi,
                "msi_data": msi_data,
            }
    except Exception:
        pass


def check_and_heal_pcie_config(pci_bdf=None):
    """
    Checks if a PCIe hot reset wiped the active Nouveau GPU's Command/BAR/MSI registers
    (which causes MMIO reads to return 0xffffffff and hangs the desktop).
    If wiped, restores BARs, MSI, Command (0x0407 with DisINTx+), and rearms MSI (0x704=0xff).
    """
    if not _SAVED_PCI_STATE:
        return False
    import struct
    bdf = pci_bdf or _SAVED_PCI_STATE.get("bdf")
    if not bdf:
        card = get_active_card()
        bdf = card.bdf if card else None
    if not bdf:
        return False
    cfg_path = f"/sys/bus/pci/devices/{bdf}/config"
    try:
        with open(cfg_path, "rb") as f:
            hdr = f.read(0x28)
        if len(hdr) < 0x28:
            return False
        cmd = struct.unpack_from("<H", hdr, 0x04)[0]
        bar0 = struct.unpack_from("<I", hdr, 0x10)[0]
        if (cmd & 0x02) != 0 and bar0 != 0:
            return False

        # PCI config space was wiped by a link reset! Restore immediately.
        bars = _SAVED_PCI_STATE["bars"]
        with open(cfg_path, "r+b", buffering=0) as f:
            # 1. Restore BAR0..BAR5
            f.seek(0x10)
            f.write(struct.pack("<6I", *bars))
            # 2. Restore MSI address, data, and enable bit BEFORE enabling memory/busmaster
            f.seek(0x6A)
            f.write(
                struct.pack(
                    "<HIIH",
                    _SAVED_PCI_STATE["msi_ctrl"],
                    _SAVED_PCI_STATE["msi_addr_lo"],
                    _SAVED_PCI_STATE["msi_addr_hi"],
                    _SAVED_PCI_STATE["msi_data"],
                )
            )
            # 3. Enable I/O + Mem + BusMaster + DisINTx (0x0407) so legacy IRQ 16 is never asserted
            f.seek(0x04)
            f.write(struct.pack("<H", 0x0407))
            # 4. Rearm NVIDIA Fermi MSI edge latch at extended PCI config offset 0x704
            f.seek(0x704)
            f.write(b"\xff")

        # Also restore HDMI audio companion function .1 on the same slot if present
        if bdf.endswith(".0"):
            aud_bdf = bdf[:-1] + "1"
            aud_cfg = f"/sys/bus/pci/devices/{aud_bdf}/config"
            aud_res = f"/sys/bus/pci/devices/{aud_bdf}/resource"
            if os.path.exists(aud_cfg) and os.path.exists(aud_res):
                with open(aud_res, "r") as rf:
                    first_line = rf.readline().strip().split()
                if len(first_line) >= 3:
                    aud_bar0 = int(first_line[0], 16) & 0xFFFFFFF0
                    if aud_bar0:
                        with open(aud_cfg, "r+b", buffering=0) as af:
                            af.seek(0x10)
                            af.write(struct.pack("<I", aud_bar0))
                            af.seek(0x04)
                            af.write(struct.pack("<H", 0x0006))

        print(f"[!] PCIe link reset detected on {bdf}! Restored BARs, MSI, and Command registers live.")
        sys.stdout.flush()
        return True
    except Exception as e:
        print(f"Warning: PCIe self-heal failed: {e}", file=sys.stderr)
        return False


def get_effective_idle_state(display_info=None):
    """
    Computes effective idle state based on display refresh rate, dot clock, and DPMS.
    Clamps to P-State 07 if display pixel clock > 135 MHz (or refresh >= 100 Hz),
    dropping to configured IDLE_STATE (03) only if at <=60 Hz / <=135 MHz or DPMS off.
    """
    configured_idle = config.get("IDLE_STATE", "03")
    if not config.get("DISPLAY_120HZ_FLOOR", True):
        return configured_idle

    if display_info is None:
        display_info = get_active_display_info()
    clk_khz, ref_hz, is_active = display_info

    # High-pixel-clock / 120 Hz floor clamp (matching NVIDIA 390.157 IMP check _nv002187kms)
    if is_active and (clk_khz > 135000 or ref_hz >= 100):
        return "07"
    return configured_idle


sysfs_telemetry_dir = None
nouveau_pci_dev_dir = None

# Maxwell 1 (GM107/GM108) PCI device IDs where nouveau-dkms 0043 enables NvDynClkGov by default
MAXWELL1_PCI_DEVID_MIN = 0x1340
MAXWELL1_PCI_DEVID_MAX = 0x13FF


def find_nouveau_pci_dir():
    """Finds /sys/class/drm/card*/device bound to the active Nouveau card without waking the GPU."""
    global nouveau_pci_dev_dir
    card = get_active_card()
    if card and os.path.isdir(card.sysfs_dir):
        nouveau_pci_dev_dir = card.sysfs_dir
        return nouveau_pci_dev_dir
    if nouveau_pci_dev_dir and os.path.isdir(nouveau_pci_dev_dir):
        return nouveau_pci_dev_dir
    return None


def is_gpu_runtime_suspended(pci_dev_dir=None):
    """
    Returns True if the Nouveau PCI device is in runtime-PM D3cold/suspended state.
    Reading power/runtime_status never wakes a runtime-suspended Optimus dGPU.
    """
    d = pci_dev_dir if pci_dev_dir is not None else find_nouveau_pci_dir()
    return nouveau_gpu.is_card_runtime_suspended(d)


def is_kernel_dynclk_gov_active(config_param_path="/sys/module/nouveau/parameters/config", pci_dev_dir=None):
    """
    Detects whether nouveau-dkms's in-kernel dynamic clock governor (NvDynClkGov, patch 0043)
    is active so nouveau-dynclockd yields automatic P-state writes and runs in telemetry-only
    coexistence mode.
    """
    explicit = None
    try:
        if os.path.exists(config_param_path):
            with open(config_param_path, "r") as f:
                raw = f.read().strip()
            for tok in raw.split(","):
                tok = tok.strip()
                if not tok:
                    continue
                if "=" in tok:
                    k, v = tok.split("=", 1)
                    if k.strip().lower() == "nvdynclkgov":
                        explicit = v.strip().lower() not in ("0", "false", "no", "off")
                elif tok.lower() == "nvdynclkgov":
                    explicit = True
    except OSError:
        pass

    if explicit is not None:
        return explicit

    # On Maxwell 1 (GM107/GM108), nouveau-dkms 0043 enables NvDynClkGov by default
    d = pci_dev_dir if pci_dev_dir is not None else find_nouveau_pci_dir()
    if d:
        try:
            with open(os.path.join(d, "device"), "r") as f:
                dev_id = int(f.read().strip(), 16)
            if MAXWELL1_PCI_DEVID_MIN <= dev_id <= MAXWELL1_PCI_DEVID_MAX:
                return True
        except (OSError, ValueError):
            pass
    return False


def find_sysfs_telemetry_dir():
    """Finds the active Nouveau card's sysfs device dir containing gpu_busy_percent."""
    global sysfs_telemetry_dir
    card = get_active_card()
    if card is not None:
        if os.path.exists(os.path.join(card.sysfs_dir, "gpu_busy_percent")):
            sysfs_telemetry_dir = card.sysfs_dir
            return card.sysfs_dir
        return None
    if sysfs_telemetry_dir and os.path.exists(os.path.join(sysfs_telemetry_dir, "gpu_busy_percent")):
        return sysfs_telemetry_dir
    for p in sorted(glob.glob("/sys/class/drm/card[0-9]*/device/gpu_busy_percent")):
        d = os.path.dirname(p)
        sysfs_telemetry_dir = d
        return d
    return None


def read_hw_gpu_busy():
    """
    Reads hardware PPWR engine busyness percentages from sysfs (< 0.05 ms).
    Returns (peak_pct, detail_dict) or (None, None) if kernel lacks sysfs counters.
    """
    d = find_sysfs_telemetry_dir()
    if not d:
        return None, None
    detail = {}
    peak = None
    detail_path = os.path.join(d, "gpu_busy_detail")
    if os.path.exists(detail_path):
        try:
            with open(detail_path, "r") as f:
                for tok in f.read().strip().split():
                    if ":" in tok:
                        k, v = tok.split(":", 1)
                        detail[k] = int(v)
            if detail:
                peak = max(detail.values())
        except Exception:
            detail = {}
            peak = None
    if peak is None:
        try:
            with open(os.path.join(d, "gpu_busy_percent"), "r") as f:
                peak = int(f.read().strip())
        except Exception:
            return None, None
    return peak, detail


def get_gpu_interrupt_rate(now):
    """
    Computes GPU hardware interrupts per second from /proc/interrupts for 'nvkm'.
    Reflects hardware command processing and buffer swaps with zero directory-walking overhead.
    """
    global prev_irq_count, prev_irq_time
    irq_rate = 0.0
    card = get_active_card()
    bdf = card.bdf if card else None
    try:
        with open("/proc/interrupts", "r") as f:
            for line in f:
                if "nvkm" in line or (bdf and bdf in line):
                    parts = line.split(":")[1].split()
                    total_counts = 0
                    for p in parts:
                        if p.isdigit():
                            total_counts += int(p)
                        else:
                            break
                    if prev_irq_time > 0 and (now - prev_irq_time) > 0.05:
                        delta = max(0, total_counts - prev_irq_count)
                        irq_rate = delta / (now - prev_irq_time)
                    prev_irq_count = total_counts
                    prev_irq_time = now
                    break
    except Exception:
        pass
    return irq_rate


def read_pid_ticks(pid_str):
    """Reads utime + stime ticks for a given PID string from /proc/<pid>/stat."""
    try:
        with open(f"/proc/{pid_str}/stat", "r") as f:
            raw = f.read()
        rparen = raw.rfind(")")
        if rparen == -1:
            return None
        fields = raw[rparen + 2 :].split()
        return int(fields[11]) + int(fields[12])
    except Exception:
        return None


def get_monitored_app_ticks():
    """Sums CPU user+sys ticks for active DRM desktop/browser clients (falls back to /proc scan only if clients node unavailable)."""
    total_ticks = 0
    if active_clients_path and os.path.exists(active_clients_path):
        seen_pids = set()
        try:
            with open(active_clients_path, "r") as f:
                lines = f.readlines()
            for line in lines[1:]:
                parts = line.split()
                if len(parts) < 2:
                    continue
                comm, pid_str = parts[0], parts[1]
                if pid_str in seen_pids or not pid_str.isdigit():
                    continue
                seen_pids.add(pid_str)
                if comm in MONITORED_APPS or is_desktop_client(comm):
                    t = read_pid_ticks(pid_str)
                    if t is not None:
                        total_ticks += t
            return total_ticks
        except Exception:
            pass
    try:
        for pid_dir in glob.glob("/proc/[0-9]*"):
            try:
                comm_path = os.path.join(pid_dir, "comm")
                with open(comm_path, "r") as f:
                    comm = f.read().strip()
                if comm in MONITORED_APPS or is_desktop_client(comm):
                    pid_str = os.path.basename(pid_dir)
                    t = read_pid_ticks(pid_str)
                    if t is not None:
                        total_ticks += t
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                continue
    except Exception:
        pass
    return total_ticks


def detect_dedicated_3d_client(irq_rate=0.0, power="AC"):
    """
    Checks if a dedicated 3D application (game, emulator, benchmark, 3D/compute app) is actively running.
    Returns (is_3d_active: bool, client_desc: str or None, desired_pstate: str).
    """
    global prev_client_ticks
    current_client_ticks = {}
    active_3d_client = None
    target_state = "0f"
    threshold = config.get("CLIENT_3D_TICK_THRESHOLD", 20)

    try:
        for client_node in [active_clients_path] + CLIENTS_CANDIDATES:
            if client_node and os.path.exists(client_node):
                try:
                    with open(client_node, "r") as f:
                        lines = f.readlines()[1:]  # skip header
                    seen_candidates = {}
                    for line in lines:
                        parts = line.split()
                        if len(parts) < 2:
                            continue
                        cmd_name = parts[0]
                        tgid = parts[1]
                        if is_desktop_client(cmd_name):
                            continue
                        seen_candidates[tgid] = cmd_name

                    for tgid, cmd_name in seen_candidates.items():
                        ticks = read_pid_ticks(tgid)
                        if ticks is None:
                            continue
                        current_client_ticks[tgid] = ticks

                        # 1. Check custom per-app profiles
                        if cmd_name in app_profiles or cmd_name.lower() in app_profiles:
                            target_state = app_profiles.get(cmd_name) or app_profiles.get(cmd_name.lower())
                            active_3d_client = f"{cmd_name}[{tgid}] (profile {target_state})"
                            break

                        # 2. Check known 3D benchmarks & games
                        if cmd_name in KNOWN_3D_APPS or cmd_name.lower() in KNOWN_3D_APPS:
                            if config.get("ALLOW_OC_10", False) and power == "AC":
                                target_state = "10"
                            else:
                                target_state = "0f"
                            active_3d_client = f"{cmd_name}[{tgid}]"
                            break

                        # 3. Check active CPU ticks on unknown DRM client
                        prev_t = prev_client_ticks.get(tgid)
                        if prev_t is not None and (ticks - prev_t) >= threshold:
                            target_state = "0f"
                            active_3d_client = f"{cmd_name}[{tgid}]"
                            break

                    prev_client_ticks = current_client_ticks
                    if active_3d_client:
                        return True, active_3d_client, target_state
                except Exception:
                    pass
    except Exception:
        pass

    prev_client_ticks = current_client_ticks

    # 4. Check hardware interrupt rate threshold
    irq_thresh = config.get("INTERRUPT_THRESHOLD", 250)
    if irq_rate >= irq_thresh and len(current_client_ticks) > 0:
        return True, f"Hardware GPU Load ({int(irq_rate)} IRQs/s)", "0f"

    return False, None, "07"


def read_manual_lock():
    """Reads /run/nouveau/mode for manual lock state ('locked:<pstate>' or 'auto').
    Falls back to persistent LOCKED_STATE in /etc/nouveau-dynclockd.conf if MODE_PATH is absent.
    """
    try:
        if os.path.exists(MODE_PATH):
            with open(MODE_PATH, "r") as f:
                val = f.read().strip().lower()
            if val.startswith("locked:"):
                st = val.split(":", 1)[1].strip()
                if st in ("03", "07", "08", "0a", "0f", "10"):
                    return st
            elif val == "auto":
                return None
    except Exception:
        pass
    locked_cfg = config.get("LOCKED_STATE", "")
    if locked_cfg in ("03", "07", "08", "0a", "0f", "10"):
        return locked_cfg
    return None


def set_pstate(target_state, reason=None):
    """Writes target pstate with explicit newline to avoid driver parsing hangs."""
    if not active_pstate_path:
        return False
    try:
        with open(active_pstate_path, "w") as f:
            f.write(f"{target_state}\n")
        if reason:
            print(f"Changed GPU clock state to: {target_state} ({reason})")
        else:
            print(f"Changed GPU clock state to: {target_state}")
        sys.stdout.flush()
        return True
    except Exception as e:
        print(f"Failed to set pstate to {target_state}: {e}", file=sys.stderr)
        return False


def read_gpuva_mapped_mib():
    """Sums mapped GPU-VA ranges from debugfs (root-only). Returns MiB or None."""
    import re as _re
    for node in get_gpuva_candidates():
        try:
            with open(node, "r") as f:
                raw = f.read()
        except Exception:
            continue
        total_bytes = 0
        for line in raw.splitlines():
            if "|" not in line or "start" in line.lower():
                continue
            parts = [p.strip() for p in line.split("|")]
            hexes = [p for p in parts if _re.fullmatch(r"0x[0-9a-fA-F]+", p)]
            if len(hexes) >= 2:
                try:
                    total_bytes += int(hexes[1], 16)
                except ValueError:
                    continue
        if total_bytes > 0:
            return total_bytes / (1024.0 * 1024.0)
    return None


def read_pstate_vram():
    """Parses the kernel VRAM: line from pstate (exact TTM accounting)."""
    import re as _re
    if not active_pstate_path:
        return None, None
    try:
        with open(active_pstate_path, "r") as f:
            for line in f:
                m = _re.match(r"VRAM:\s*(\d+)\s*MiB\s*/\s*(\d+)\s*MiB", line.strip())
                if m:
                    return float(m.group(1)), int(m.group(2))
    except Exception:
        pass
    return None, None


def publish_runtime_telemetry(status_dict, runtime_suspended=False):
    """
    Publishes world-readable snapshots of debugfs pstate, clients, vram, and governor status
    into /run/nouveau/ so unprivileged CLI/TUI tools never freeze or block on sudo.
    When runtime_suspended=True (Optimus D3cold), debugfs reads are skipped to avoid waking the dGPU.
    """
    try:
        os.makedirs(SNAPSHOT_DIR, mode=0o755, exist_ok=True)
        try:
            os.chmod(SNAPSHOT_DIR, 0o755)
        except Exception:
            pass

        # 1. Mirror pstate (skip when D3cold suspended)
        if not runtime_suspended and active_pstate_path and os.path.exists(active_pstate_path):
            try:
                with open(active_pstate_path, "r") as src:
                    content = src.read()
                tmp = PSTATE_SNAPSHOT + ".tmp"
                with open(tmp, "w") as dst:
                    dst.write(content)
                os.chmod(tmp, 0o644)
                os.replace(tmp, PSTATE_SNAPSHOT)
            except Exception:
                pass

        # 2. Mirror clients (skip when D3cold suspended)
        if not runtime_suspended and active_clients_path and os.path.exists(active_clients_path):
            try:
                with open(active_clients_path, "r") as src:
                    content = src.read()
                tmp = CLIENTS_SNAPSHOT + ".tmp"
                with open(tmp, "w") as dst:
                    dst.write(content)
                os.chmod(tmp, 0o644)
                os.replace(tmp, CLIENTS_SNAPSHOT)
            except Exception:
                pass

        # 3. Mode file permissions (ensure world-writable so non-root can lock/unlock)
        if not os.path.exists(MODE_PATH):
            try:
                initial_mode = f"locked:{config['LOCKED_STATE']}\n" if config.get("LOCKED_STATE") else "auto\n"
                with open(MODE_PATH, "w") as f:
                    f.write(initial_mode)
                os.chmod(MODE_PATH, 0o666)
            except Exception:
                pass
        else:
            try:
                os.chmod(MODE_PATH, 0o666)
            except Exception:
                pass

        # 4. VRAM snapshot (skip when D3cold suspended)
        if not runtime_suspended:
            used, total, source = None, None, None
            pused, ptotal = read_pstate_vram()
            if pused is not None:
                used, total, source = pused, ptotal, "pstate"
            else:
                gu = read_gpuva_mapped_mib()
                if gu is not None:
                    used, source = gu, "gpuva"
            if used is not None:
                tmp = VRAM_SNAPSHOT + ".tmp"
                with open(tmp, "w") as f:
                    f.write(f"used_mib={used:.1f}\n")
                    if total is not None:
                        f.write(f"total_mib={total}\n")
                    f.write(f"source={source}\nupdated={int(time.time())}\n")
                os.chmod(tmp, 0o644)
                os.replace(tmp, VRAM_SNAPSHOT)

        # 5. Status file (tag with governed card/BDF so multi-GPU CLI/TUI never mixes snapshots)
        card = active_card
        out_status = dict(status_dict)
        if card is not None:
            out_status.setdefault("card", card.card)
            out_status.setdefault("pci_bdf", card.bdf)
            out_status.setdefault("gpu_name", card.label)
        tmp = STATUS_SNAPSHOT + ".tmp"
        with open(tmp, "w") as f:
            for k, v in out_status.items():
                f.write(f"{k}={v}\n")
            f.write(f"updated={int(time.time())}\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, STATUS_SNAPSHOT)
    except Exception:
        pass


def get_mode_mtime_ns():
    """Returns nanosecond mtime of MODE_PATH, or 0 if absent."""
    try:
        return os.stat(MODE_PATH).st_mtime_ns
    except OSError:
        return 0


def sleep_interruptible(duration, last_mode_mtime_ns):
    """Sleeps up to duration seconds, waking early if /run/nouveau/mode is modified."""
    end_time = time.monotonic() + duration
    while time.monotonic() < end_time:
        try:
            if get_mode_mtime_ns() != last_mode_mtime_ns:
                break
        except Exception:
            pass
        time.sleep(min(0.02, max(0.005, end_time - time.monotonic())))
def handle_signal(signum, frame):
    print(f"Received signal {signum}. Reverting to safe clock state 07 before exit...")
    sys.stdout.flush()
    set_pstate("07", "daemon shutdown")
    sys.exit(0)


def main():
    global prev_app_ticks, thermal_throttled
    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGHUP, handle_sighup)

    load_config()
    target_card = get_active_card(refresh=True)
    init_pcie_link_protection()
    battery_throttled = False
    uevent_mon = UeventMonitor()
    cached_power = get_power_source()
    last_power_check = time.monotonic()

    disp_info = get_active_display_info(force_state_read=True)
    last_disp_state_read = time.monotonic()
    DISPLAY_STATE_REFRESH_SEC = 15.0
    disp_clk, disp_ref, disp_active = disp_info
    init_idle = get_effective_idle_state(disp_info)

    gpu_desc = f"{target_card.card} [{target_card.bdf}] — {target_card.label}" if target_card else "auto (waiting for Nouveau DRM)"
    print("================================================================================")
    print(" 🚀 Nouveau Dynamic Frequency & P-State Governor")
    print(f" • Target GPU:         {gpu_desc}")
    print(f" • Configured Idle:    {config['IDLE_STATE']}")
    print(f" • Effective Floor:    {init_idle} (Display: {disp_clk/1000:.1f} MHz dot clk, {disp_ref} Hz)")
    print(f" • 120 Hz Floor Guard: {'Enabled (clamps to 07)' if config['DISPLAY_120HZ_FLOOR'] else 'Disabled'}")
    print(f" • Thermal Cap Limit:  {config['THROTTLE_TEMP']} °C (Hysteresis: {config['THROTTLE_HYST']} °C)")
    print(f" • Battery Cap:        {'07 (P8) on DC' if config['BATTERY_CAP'] else 'disabled'} (Power: {cached_power}, uevent={'on' if uevent_mon.active else 'poll'})")
    print(f" • Hold-Down Timers:   0f->07: {config['HOLD_0F_SECONDS']}s | 07->idle: {config['HOLD_07_SECONDS']}s")
    print(f" • Poll Interval:      {config['POLL_INTERVAL']} s")
    print(f" • App Profiles:       {len(app_profiles)} custom mappings loaded from {config['PROFILES_DIR']}")
    print("================================================================================")
    sys.stdout.flush()

    if not wait_for_pstate_node(15):
        print("Error: pstate node did not appear within 15s. Nouveau driver not loaded or debugfs not mounted?", file=sys.stderr)
        sys.exit(1)

    if _SAVED_PCI_STATE is None:
        init_pcie_link_protection()

    kernel_gov_active = is_kernel_dynclk_gov_active()
    if kernel_gov_active:
        print("[i] In-kernel NvDynClkGov detected: running in telemetry-only coexistence mode (auto P-state writes yielded to kernel).")
        sys.stdout.flush()

    # Seed /run/nouveau/mode from persistent LOCKED_STATE if configured
    if config.get("LOCKED_STATE") and not os.path.exists(MODE_PATH):
        try:
            os.makedirs(SNAPSHOT_DIR, mode=0o755, exist_ok=True)
            with open(MODE_PATH, "w") as f:
                f.write(f"locked:{config['LOCKED_STATE']}\n")
            os.chmod(MODE_PATH, 0o666)
            print(f"[*] Restored persistent manual lock from config: LOCKED_STATE={config['LOCKED_STATE']}")
            sys.stdout.flush()
        except Exception:
            pass

    # Force initial idle floor immediately at boot/startup (unless kernel governor owns auto scaling or GPU is D3cold)
    if not kernel_gov_active and not is_gpu_runtime_suspended() and not read_manual_lock():
        print(f"[*] Initializing GPU to low-power state: {init_idle}...")
        sys.stdout.flush()
        set_pstate(init_idle, "initial boot idle")
        apply_auto_cstate(0.0, init_idle, "initial boot idle")

    prev_app_ticks = get_monitored_app_ticks()
    confirm_3d_polls = 0
    last_3d_time = 0.0
    last_activity_time = 0.0
    last_3d_client = None
    desired_3d_state = "0f"

    while True:
        now = time.monotonic()

        # Drain kernel uevents (power_supply / drm) to avoid per-second ACPI EC & drm_modeset_lock_all stalls
        uevents = uevent_mon.poll_subsystems()

        # Check for config file changes
        check_config_reload()

        # Optimus Runtime-PM (D3cold) safety: never poll debugfs/hwmon/PCIe while dGPU is suspended
        mode_mtime_ns = get_mode_mtime_ns()
        if is_gpu_runtime_suspended():
            _invalidate_cstate_cache()
            status_dict = {
                "mode": "suspended",
                "mode_mtime_ns": mode_mtime_ns,
                "runtime_suspended": "true",
                "kernel_dynclk_gov": str(kernel_gov_active).lower(),
                "active_pstate": "D3cold",
                "target_pstate": "D3cold",
                "power_source": cached_power,
            }
            publish_runtime_telemetry(status_dict, runtime_suspended=True)
            sleep_interruptible(config["POLL_INTERVAL"], mode_mtime_ns)
            continue

        # Verify PCIe config space integrity (auto-heal if link reset wiped BARs/MSI)
        check_and_heal_pcie_config()

        # Track display resolution & refresh rate (re-read dri/0/state on drm uevent, DPMS Off->On,
        # or a low-frequency 15s fallback to catch RandR mode switches that emit no DRM uevent)
        force_disp_read = ("drm" in uevents) or ((now - last_disp_state_read) >= DISPLAY_STATE_REFRESH_SEC)
        if force_disp_read:
            last_disp_state_read = now
        disp_info = get_active_display_info(cached_info=disp_info, force_state_read=force_disp_read)
        effective_idle = get_effective_idle_state(disp_info)

        # Track hardware interrupt rate and PPWR hardware busyness (if kernel exposes sysfs)
        irq_rate = get_gpu_interrupt_rate(now)
        hw_peak, hw_detail = read_hw_gpu_busy()

        # 1. Thermal protection check
        gpu_temp = get_gpu_temp()
        if gpu_temp is not None:
            if not thermal_throttled and gpu_temp >= config["THROTTLE_TEMP"]:
                thermal_throttled = True
                print(f"[!] Thermal threshold reached: GPU temp {gpu_temp:.1f}°C >= {config['THROTTLE_TEMP']}°C. Throttling cap to state 07.")
                sys.stdout.flush()
            elif thermal_throttled and gpu_temp <= (config["THROTTLE_TEMP"] - config["THROTTLE_HYST"]):
                thermal_throttled = False
                print(f"[✓] Thermal threshold cleared: GPU temp {gpu_temp:.1f}°C <= {config['THROTTLE_TEMP'] - config['THROTTLE_HYST']}°C. Restoring full capability.")
                sys.stdout.flush()

        # 2. Power-source check (event-driven via power_supply uevent; avoids 100ms+ ACPI EC stall per tick)
        if "power_supply" in uevents or (not uevent_mon.active and (now - last_power_check) >= 60.0):
            cached_power = get_power_source()
            last_power_check = now
        power = cached_power
        on_battery = config["BATTERY_CAP"] and power == "BAT"
        if on_battery and not battery_throttled:
            battery_throttled = True
            print("[!] On battery power (DC): kernel & daemon capping max clock to state 07 (PCIe Gen1 2.5 GT/s).")
            sys.stdout.flush()
        elif not on_battery and battery_throttled:
            battery_throttled = False
            print("[✓] AC power restored: full capability unlocked (PCIe Gen2 5.0 GT/s).")
            sys.stdout.flush()

        # 3. Check manual lock override (/run/nouveau/mode or persistent LOCKED_STATE)
        manual_state = read_manual_lock()
        if manual_state:
            capped = thermal_throttled or battery_throttled
            target_state = "07" if (capped and manual_state in ("0a", "0f", "10")) else manual_state
            current_hardware_state = get_current_pstate()
            if current_hardware_state != target_state:
                set_pstate(target_state, f"manual lock {manual_state}")
                current_hardware_state = get_current_pstate()

            # Manual lock fixes the P-State only; still scale C-State by load within it
            cstate_load_pct = cstate_load_percent(
                irq_rate >= config.get("INTERRUPT_THRESHOLD", 1000), hw_peak, False, hw_detail
            )
            cstate_info = apply_auto_cstate(
                cstate_load_pct,
                current_hardware_state or target_state,
                f"manual lock {manual_state}",
            )

            status_dict = {
                "mode": f"locked:{manual_state}",
                "mode_mtime_ns": mode_mtime_ns,
                "runtime_suspended": "false",
                "kernel_dynclk_gov": str(kernel_gov_active).lower(),
                "active_pstate": current_hardware_state or target_state,
                "target_pstate": target_state,
                "idle_floor": effective_idle,
                "display_clock_khz": disp_info[0],
                "display_refresh_hz": disp_info[1],
                "gpu_temp": f"{gpu_temp:.1f}" if gpu_temp else "N/A",
                "thermal_throttled": str(thermal_throttled).lower(),
                "power_source": power,
                "battery_throttled": str(battery_throttled).lower(),
                "interrupts_per_sec": f"{irq_rate:.1f}",
                "gpu_busy_percent": hw_peak if hw_peak is not None else "N/A",
                "gpu_busy_detail": hw_detail if hw_detail else {},
            }
            status_dict.update(build_cstate_status(cstate_info))
            publish_runtime_telemetry(status_dict)
            sleep_interruptible(config["POLL_INTERVAL"], mode_mtime_ns)
            continue

        # 3b. Coexistence with in-kernel NvDynClkGov: publish telemetry without fighting kernel P-state writes
        if kernel_gov_active:
            current_hardware_state = get_current_pstate()
            status_dict = {
                "mode": "kernel_gov",
                "mode_mtime_ns": mode_mtime_ns,
                "runtime_suspended": "false",
                "kernel_dynclk_gov": "true",
                "active_pstate": current_hardware_state or "auto",
                "target_pstate": current_hardware_state or "auto",
                "idle_floor": effective_idle,
                "display_clock_khz": disp_info[0],
                "display_refresh_hz": disp_info[1],
                "gpu_temp": f"{gpu_temp:.1f}" if gpu_temp else "N/A",
                "thermal_throttled": str(thermal_throttled).lower(),
                "power_source": power,
                "battery_throttled": str(battery_throttled).lower(),
                "interrupts_per_sec": f"{irq_rate:.1f}",
                "gpu_busy_percent": hw_peak if hw_peak is not None else "N/A",
                "gpu_busy_detail": hw_detail if hw_detail else {},
            }
            publish_runtime_telemetry(status_dict)
            sleep_interruptible(config["POLL_INTERVAL"], mode_mtime_ns)
            continue

        # 4. Check for dedicated 3D apps or high hardware GPU utilization
        raw_3d, client_desc, client_target_state = detect_dedicated_3d_client(irq_rate, power)
        if not raw_3d and hw_peak is not None:
            gr_pct = hw_detail.get("gr", hw_peak)
            fb_pct = hw_detail.get("fb", 0)
            high_thresh = config.get("BUSY_HIGH_THRESHOLD", 45)
            if gr_pct >= high_thresh or fb_pct >= max(50, high_thresh):
                raw_3d = True
                client_desc = f"HW GPU Load (gr:{gr_pct}% fb:{fb_pct}%)"
                client_target_state = "10" if (config.get("ALLOW_OC_10", False) and power == "AC") else "0f"

        if raw_3d:
            confirm_3d_polls += 1
            last_3d_client = client_desc
            desired_3d_state = client_target_state
        else:
            confirm_3d_polls = 0

        # Known 3D apps and profile matches scale on first poll; unknown active DRM clients / HW load require confirmation
        is_immediate = client_desc and (
            client_desc.split("[")[0] in KNOWN_3D_APPS
            or client_desc.split("[")[0] in app_profiles
            or "profile" in client_desc
        )
        required_polls = 1 if is_immediate else max(1, config.get("UPCLOCK_3D_CONFIRM_POLLS", 2))
        dedicated_3d = raw_3d and (confirm_3d_polls >= required_polls)

        if dedicated_3d:
            last_3d_time = now
            last_activity_time = now

        # 5. Check for 2D/compositor/video/browser load (hardware PPWR counters if available, else /proc fallback)
        if hw_peak is not None:
            browser_active = (hw_peak >= config.get("BUSY_LOW_THRESHOLD", 5)) or (irq_rate >= 100)
            load_2d_reason = (
                f"HW GPU load ({hw_peak}%, gr:{hw_detail.get('gr', 0)}% fb:{hw_detail.get('fb', 0)}%)"
                if hw_detail else f"HW GPU load ({hw_peak}%)"
            )
        else:
            current_ticks = get_monitored_app_ticks()
            tick_delta = max(0, current_ticks - prev_app_ticks)
            prev_app_ticks = current_ticks
            browser_active = (tick_delta > config["LOAD_TICK_THRESHOLD"])
            load_2d_reason = f"2D/browser load ({tick_delta} ticks)"

        if browser_active:
            last_activity_time = now

        # 6. Determine target state with PowerMizer hold-down hysteresis
        capped = thermal_throttled or battery_throttled
        hold_0f_sec = max(1, config.get("HOLD_0F_SECONDS", 8))
        hold_07_sec = max(1, config.get("HOLD_07_SECONDS", 5))
        load_2d_state = config.get("LOAD_2D_STATE", "07")
        if capped and load_2d_state in ("0a", "0f"):
            load_2d_state = "07"
        reason = None

        if dedicated_3d or (last_3d_time > 0 and (now - last_3d_time) < hold_0f_sec):
            if capped:
                target_state = "07"
                reason = "3D active (capped)"
            else:
                target_state = desired_3d_state
                reason = f"3D client: {last_3d_client}" if dedicated_3d else f"{desired_3d_state} hold-down"
        elif browser_active or (last_activity_time > 0 and (now - last_activity_time) < hold_07_sec):
            # Desktop/browser/video load or stepping down from 0f: hold at configured 2D load state (default 07)
            target_state = load_2d_state
            reason = load_2d_reason if browser_active else f"{load_2d_state} hold-down"
        else:
            target_state = effective_idle
            reason = f"idle ({'120Hz floor' if effective_idle == '07' else 'standard'})"

        if target_state:
            current_hardware_state = get_current_pstate()
            if current_hardware_state != target_state:
                set_pstate(target_state, reason)
                current_hardware_state = get_current_pstate()

        # Select cstate within the current pstate based on load (kernel resets cstate to auto on pstate change)
        cstate_load_pct = cstate_load_percent(dedicated_3d, hw_peak, browser_active, hw_detail)
        cstate_info = apply_auto_cstate(
            cstate_load_pct, current_hardware_state or target_state, reason
        )

        # Publish world-readable snapshots
        status_dict = {
            "mode": "auto",
            "mode_mtime_ns": mode_mtime_ns,
            "active_pstate": current_hardware_state or target_state,
            "target_pstate": target_state,
            "idle_floor": effective_idle,
            "display_clock_khz": disp_info[0],
            "display_refresh_hz": disp_info[1],
            "gpu_temp": f"{gpu_temp:.1f}" if gpu_temp else "N/A",
            "thermal_throttled": str(thermal_throttled).lower(),
            "power_source": power,
            "battery_throttled": str(battery_throttled).lower(),
            "interrupts_per_sec": f"{irq_rate:.1f}",
            "gpu_busy_percent": hw_peak if hw_peak is not None else "N/A",
            "gpu_busy_detail": hw_detail if hw_detail else {},
        }
        status_dict.update(build_cstate_status(cstate_info))
        publish_runtime_telemetry(status_dict)

        sleep_interruptible(config["POLL_INTERVAL"], mode_mtime_ns)


if __name__ == "__main__":
    main()
