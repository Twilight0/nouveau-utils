#!/usr/bin/env python3
"""
nouveau_gpu — Shared GPU discovery, card selection, D3cold-safe telemetry, and
parsing helpers for nouveau-ctrl, nouveau-tui, and nouveau-dynclockd.py.
"""
from dataclasses import dataclass
import glob
import os
import re
import subprocess
import time

CONFIG_PATH = "/etc/nouveau-dynclockd.conf"
SNAPSHOT_DIR = "/run/nouveau"
UNSAFE_SMM_HWMON_DRIVERS = {"dell_smm", "i8k"}
PCI_IDS_PATHS = (
    "/usr/share/hwdata/pci.ids",
    "/usr/share/misc/pci.ids",
    "/usr/share/pci.ids",
)

PSTATE_LABELS = {
    "03": "P12 Low-Power Standby / Idle",
    "07": "P8  Standard 2D Desktop",
    "08": "P8  Standard 2D Desktop",
    "0a": "P5  Intermediate / Mid Performance",
    "0f": "P0  Full 3D Performance",
    "10": "OC  Boost / Overclock",
}

PSTATE_WATTS = {
    "03": 4.2,
    "07": 8.5,
    "0a": 19.5,
    "0f": 38.0,
    "10": 46.5,
}

SPARK_CHARS = " ▂▃▄▅▆▇█"

_GPU_NAME_CACHE = {}
_CARD_NAME_RE = re.compile(r"^card(\d+)$")
_BDF_SHORT_RE = re.compile(r"^[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]$")
_BDF_FULL_RE = re.compile(r"^[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]$")


@dataclass
class CardInfo:
    """Metadata for a discovered Nouveau DRM/PCI GPU."""
    card: str
    index: int
    bdf: str
    sysfs_dir: str
    pci_dir: str
    vendor_id: str = None
    device_id: str = None
    label: str = "NVIDIA Nouveau GPU"
    short_label: str = "Nouveau"
    runtime_suspended: bool = False


def read_sysfs(path):
    """Reads a standard world-readable sysfs node, returning stripped text or None."""
    try:
        with open(path, "r") as f:
            return f.read().strip()
    except Exception:
        return None


def render_sparkline(samples, min_val=0.0, max_val=100.0, width=20):
    """Render a compact Unicode block sparkline for recent numeric samples."""
    vals = list(samples)[-width:]
    if not vals:
        return ""
    span = max_val - min_val
    if span <= 0:
        span = 1.0
    out = []
    for v in vals:
        norm = (v - min_val) / span
        idx = max(0, min(7, int(round(norm * 7))))
        out.append(SPARK_CHARS[idx])
    return "".join(out)


def estimate_power_watts(active_id):
    """Estimate board power draw in Watts from active P-state."""
    if not active_id:
        return None
    return PSTATE_WATTS.get(str(active_id).lower())


def parse_clock_kv(raw):
    """Parses 'gpc:<kHz> mem:<kHz>' from nouveau-dkms 0039 sysfs nodes into MHz dict."""
    if not raw:
        return None
    out = {}
    for tok in raw.strip().split():
        if ":" in tok:
            k, v = tok.split(":", 1)
            try:
                khz = int(v)
                out[k] = khz // 1000 if khz >= 10000 else khz
            except ValueError:
                pass
    return out if out else None


def parse_drm_size_mib(val_str):
    """Parses a DRM fdinfo size string (e.g. '24576 KiB', '128 MiB') into MiB."""
    if not val_str:
        return None
    parts = val_str.strip().split()
    try:
        num = float(parts[0])
    except (ValueError, IndexError):
        return None
    unit = parts[1].lower() if len(parts) > 1 else "b"
    if unit.startswith("g"):
        return num * 1024.0
    if unit.startswith("m"):
        return num
    if unit.startswith("k"):
        return num / 1024.0
    return num / (1024.0 * 1024.0)


def get_pid_drm_fdinfo(pid, proc_root="/proc"):
    """Reads per-PID Nouveau VRAM/GTT usage from /proc/<pid>/fdinfo/*, deduplicated by drm-client-id."""
    fdinfo_dir = os.path.join(proc_root, str(pid), "fdinfo")
    if not os.path.isdir(fdinfo_dir):
        return None
    clients_by_id = {}
    try:
        entries = os.listdir(fdinfo_dir)
    except OSError:
        return None
    for fd_name in entries:
        try:
            with open(os.path.join(fdinfo_dir, fd_name), "r") as f:
                data = f.read()
        except OSError:
            continue
        if "drm-driver:" not in data:
            continue
        fields = {}
        for line in data.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                fields[k.strip()] = v.strip()
        if fields.get("drm-driver") != "nouveau":
            continue
        vram_raw = fields.get("drm-total-vram") or fields.get("drm-memory-vram")
        gtt_raw = fields.get("drm-total-gtt") or fields.get("drm-memory-gtt")
        if vram_raw is None and gtt_raw is None:
            continue
        cid = fields.get("drm-client-id") or f"fd:{fd_name}"
        if cid in clients_by_id:
            continue
        clients_by_id[cid] = {
            "vram_mib": parse_drm_size_mib(vram_raw) or 0.0,
            "resident_vram_mib": parse_drm_size_mib(fields.get("drm-resident-vram")) or 0.0,
            "gtt_mib": parse_drm_size_mib(gtt_raw) or 0.0,
        }
    if not clients_by_id:
        return None
    return {
        "vram_mib": sum(c["vram_mib"] for c in clients_by_id.values()),
        "resident_vram_mib": sum(c["resident_vram_mib"] for c in clients_by_id.values()),
        "gtt_mib": sum(c["gtt_mib"] for c in clients_by_id.values()),
    }


def read_status_snapshot(snapshot_path="/run/nouveau/status"):
    """Read /run/nouveau/status into a dict of key -> value strings."""
    data = {}
    try:
        if os.path.exists(snapshot_path):
            with open(snapshot_path, "r") as f:
                for line in f:
                    if "=" in line:
                        k, v = line.strip().split("=", 1)
                        data[k.strip()] = v.strip()
    except Exception:
        pass
    return data


def get_snapshot_field(key, snapshot_path="/run/nouveau/status"):
    """Read a single key from /run/nouveau/status if present."""
    return read_status_snapshot(snapshot_path).get(key)


def ensure_dir(path, mode=0o755, allow_sudo=True):
    """Ensures directory exists, falling back to sudo mkdir -p when unprivileged."""
    if not path or os.path.isdir(path):
        return True
    try:
        os.makedirs(path, mode=mode, exist_ok=True)
        return True
    except PermissionError:
        if not allow_sudo:
            return False
        try:
            res = subprocess.run(["sudo", "mkdir", "-p", path], capture_output=True, timeout=10)
            return res.returncode == 0
        except Exception:
            return False
    except OSError:
        return False


def read_configured_card(config_path=CONFIG_PATH):
    """Reads CARD=<value> from nouveau-dynclockd.conf, returning None for empty/'auto'."""
    if not config_path or not os.path.exists(config_path):
        return None
    try:
        with open(config_path, "r") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                if k.strip().upper() == "CARD":
                    val = v.strip().strip("\"'")
                    if not val or val.lower() == "auto":
                        return None
                    return val
    except OSError:
        pass
    return None


def is_card_runtime_suspended(card_or_sysfs_dir):
    """
    Returns True if the given CardInfo or sysfs device directory is in D3cold/suspended state.
    Reading power/runtime_status never wakes a runtime-suspended Optimus dGPU.
    """
    if card_or_sysfs_dir is None:
        return False
    if isinstance(card_or_sysfs_dir, CardInfo):
        d = card_or_sysfs_dir.sysfs_dir
    else:
        d = str(card_or_sysfs_dir)
    if not d:
        return False
    status = read_sysfs(os.path.join(d, "power", "runtime_status"))
    return bool(status and status.strip().lower() == "suspended")


def _clean_hex_id(val):
    if not val:
        return None
    s = val.strip().lower()
    if s.startswith("0x"):
        s = s[2:]
    return s if re.fullmatch(r"[0-9a-f]{4}", s) else None


def lookup_pci_ids_name(vendor_id, device_id, pci_ids_paths=PCI_IDS_PATHS):
    """
    Looks up a PCI device name in system pci.ids without spawning subprocesses
    or waking a D3cold-suspended GPU.
    """
    vid = _clean_hex_id(vendor_id)
    did = _clean_hex_id(device_id)
    if not vid or not did:
        return None

    for path in pci_ids_paths:
        if not os.path.isfile(path):
            continue
        in_vendor = False
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if not line or line.startswith("#"):
                        continue
                    if not line[0].isspace():
                        if in_vendor:
                            break
                        if line[:4].lower() == vid and (len(line) == 4 or line[4].isspace()):
                            in_vendor = True
                    elif in_vendor and line.startswith("\t") and not line.startswith("\t\t"):
                        rest = line[1:]
                        if rest[:4].lower() == did and (len(rest) == 4 or rest[4].isspace()):
                            name = rest[4:].strip()
                            if name:
                                return name
                            break
        except OSError:
            continue
    return None


def short_gpu_name(full_label, fallback="Nouveau"):
    """Extracts a compact GPU name (e.g. 'GT 520M', 'GT 555M') for compact badges."""
    if not full_label:
        return fallback
    # Prefer bracketed marketing name like [GeForce GT 520M] or [Quadro K1100M]
    for m in re.finditer(r"\[([^\]]+)\]", full_label):
        inner = m.group(1).strip()
        if re.fullmatch(r"[0-9a-fA-F]{4}:[0-9a-fA-F]{4}", inner):
            continue
        inner = re.sub(r"^GeForce\s+", "", inner, flags=re.IGNORECASE)
        if inner:
            return inner[:22]
    cleaned = re.sub(r"\s*\[[0-9a-fA-F]{4}:[0-9a-fA-F]{4}\].*$", "", full_label)
    cleaned = re.sub(r"^NVIDIA\s+(Corporation\s+)?", "", cleaned, flags=re.IGNORECASE).strip()
    return cleaned[:22] if cleaned else fallback


def detect_gpu_name(bdf, vendor_id=None, device_id=None, runtime_suspended=False, pci_ids_paths=PCI_IDS_PATHS):
    """
    Resolves a human-readable GPU chipset/model label dynamically.
    Uses cached lspci output when active, falling back to pci.ids (always used
    first when runtime_suspended=True to avoid any D3cold wakeup).
    """
    vid = _clean_hex_id(vendor_id)
    did = _clean_hex_id(device_id)
    cache_key = (bdf, vid, did)
    if cache_key in _GPU_NAME_CACHE:
        return _GPU_NAME_CACHE[cache_key]

    label = None
    if bdf and not runtime_suspended:
        try:
            out = subprocess.run(
                ["lspci", "-s", bdf, "-nn"],
                capture_output=True,
                text=True,
                timeout=2,
            )
            if out.returncode == 0 and out.stdout.strip():
                line = out.stdout.strip().splitlines()[0]
                line = line.split(": ", 1)[-1]
                line = re.sub(
                    r"^(?:VGA compatible controller|3D controller|Display controller)\s*(?:\[[0-9a-fA-F]{4}\])?:\s*",
                    "",
                    line,
                )
                line = line.replace("NVIDIA Corporation ", "NVIDIA ")
                line = line.strip()
                if line:
                    label = line
        except Exception:
            pass

    if not label and vid and did:
        pci_name = lookup_pci_ids_name(vid, did, pci_ids_paths=pci_ids_paths)
        if pci_name:
            prefix = "NVIDIA " if vid == "10de" and not pci_name.lower().startswith("nvidia") else ""
            label = f"{prefix}{pci_name} [{vid}:{did}]"
        else:
            label = f"NVIDIA Nouveau [{vid}:{did}] ({bdf})" if bdf else f"NVIDIA Nouveau [{vid}:{did}]"
    elif not label:
        label = f"NVIDIA Nouveau ({bdf})" if bdf else "NVIDIA Nouveau GPU"

    _GPU_NAME_CACHE[cache_key] = label
    return label


def discover_nouveau_cards(
    drm_root="/sys/class/drm",
    pci_root="/sys/bus/pci/devices",
    resolve_names=True,
    pci_ids_paths=PCI_IDS_PATHS,
):
    """
    Discovers all DRM cards currently bound to the 'nouveau' driver via sysfs.
    Sorted numerically by DRM card index (card0, card1, ..., card10).
    Never wakes D3cold-suspended GPUs or opens /dev/dri/card*.
    """
    cards = []
    if not os.path.isdir(drm_root):
        return cards
    try:
        entries = os.listdir(drm_root)
    except OSError:
        return cards

    matched = []
    for entry in entries:
        m = _CARD_NAME_RE.match(entry)
        if m:
            matched.append((int(m.group(1)), entry))
    matched.sort(key=lambda item: item[0])

    for idx, card_name in matched:
        sysfs_dir = os.path.join(drm_root, card_name, "device")
        drv_link = os.path.join(sysfs_dir, "driver")
        try:
            if os.path.basename(os.path.realpath(drv_link)) != "nouveau":
                continue
        except OSError:
            continue

        try:
            bdf = os.path.basename(os.path.realpath(sysfs_dir))
        except OSError:
            bdf = ""

        pci_dir = os.path.join(pci_root, bdf) if bdf else sysfs_dir
        vendor_id = read_sysfs(os.path.join(sysfs_dir, "vendor"))
        device_id = read_sysfs(os.path.join(sysfs_dir, "device"))
        suspended = is_card_runtime_suspended(sysfs_dir)

        if resolve_names:
            label = detect_gpu_name(
                bdf,
                vendor_id=vendor_id,
                device_id=device_id,
                runtime_suspended=suspended,
                pci_ids_paths=pci_ids_paths,
            )
            short_lbl = short_gpu_name(label, fallback=card_name)
        else:
            label = f"NVIDIA Nouveau ({bdf})" if bdf else f"NVIDIA Nouveau ({card_name})"
            short_lbl = card_name

        cards.append(
            CardInfo(
                card=card_name,
                index=idx,
                bdf=bdf,
                sysfs_dir=sysfs_dir,
                pci_dir=pci_dir,
                vendor_id=vendor_id,
                device_id=device_id,
                label=label,
                short_label=short_lbl,
                runtime_suspended=suspended,
            )
        )
    return cards


def normalize_card_selector(selector):
    """Normalizes a user card selector ('card1', '1', '01:00.0', '0000:01:00.0')."""
    if selector is None:
        return None
    s = str(selector).strip()
    if not s or s.lower() == "auto":
        return None
    if _BDF_SHORT_RE.match(s):
        return f"0000:{s.lower()}"
    return s.lower()


def match_card(cards, selector):
    """Finds a CardInfo in cards matching cardN, numeric index, or PCI BDF."""
    norm = normalize_card_selector(selector)
    if not norm:
        return cards[0] if cards else None
    for c in cards:
        if norm == c.card.lower():
            return c
        if norm.isdigit() and int(norm) == c.index:
            return c
        if c.bdf and norm == c.bdf.lower():
            return c
        if c.bdf and c.bdf.lower().startswith("0000:") and norm == c.bdf.lower()[5:]:
            return c
    return None


def select_nouveau_card(
    selector=None,
    cards=None,
    env=None,
    config_path=CONFIG_PATH,
    drm_root="/sys/class/drm",
    pci_root="/sys/bus/pci/devices",
    resolve_names=True,
):
    """
    Resolves the active Nouveau card using precedence:
      explicit selector -> NOUVEAU_CARD env -> CARD= in config -> first detected card.
    Returns (selected_card, all_cards, error_msg).
    """
    all_cards = list(cards) if cards is not None else discover_nouveau_cards(
        drm_root=drm_root,
        pci_root=pci_root,
        resolve_names=resolve_names,
    )
    env_map = os.environ if env is None else env

    explicit = normalize_card_selector(selector)
    if explicit is None:
        explicit = normalize_card_selector(env_map.get("NOUVEAU_CARD"))
    if explicit is None:
        explicit = normalize_card_selector(read_configured_card(config_path))

    if not all_cards:
        if explicit:
            return None, [], f"Requested Nouveau card '{explicit}' not found (no Nouveau DRM cards detected)."
        return None, [], None

    if explicit is None:
        return all_cards[0], all_cards, None

    matched = match_card(all_cards, explicit)
    if matched is not None:
        return matched, all_cards, None

    avail = ", ".join(f"{c.card} ({c.bdf})" for c in all_cards)
    return None, all_cards, f"Requested Nouveau card '{explicit}' not found. Detected: {avail}"


def card_debugfs_dirs(card=None, debugfs_root="/sys/kernel/debug/dri"):
    """
    Returns ordered debugfs directories for the given CardInfo (or legacy fallback
    when no card was discovered). Safe for both root and unprivileged callers.
    """
    dirs = []

    def _add(p):
        if p and p not in dirs:
            dirs.append(p)

    if card is not None:
        if card.bdf:
            _add(os.path.join(debugfs_root, card.bdf))
        _add(os.path.join(debugfs_root, str(card.index)))
        # When running as root (debugfs readable), also match any alternate minor dir for this BDF
        if os.path.isdir(debugfs_root):
            try:
                names = sorted(os.listdir(debugfs_root))
            except OSError:
                names = []
            for name in names:
                p = os.path.join(debugfs_root, name)
                if p in dirs:
                    continue
                name_file = os.path.join(p, "name")
                try:
                    with open(name_file, "r") as f:
                        content = f.read().strip()
                except OSError:
                    continue
                if content.startswith("nouveau") and (not card.bdf or card.bdf in content):
                    _add(p)
        return dirs

    # Fallback when no card is discovered (e.g. unit test / non-sysfs container)
    if os.path.isdir(debugfs_root):
        try:
            names = sorted(os.listdir(debugfs_root))
        except OSError:
            names = []
        for name in names:
            p = os.path.join(debugfs_root, name)
            try:
                with open(os.path.join(p, "name"), "r") as f:
                    if f.read().strip().startswith("nouveau"):
                        _add(p)
            except OSError:
                continue
    _add(os.path.join(debugfs_root, "0"))
    _add(os.path.join(debugfs_root, "128"))
    return dirs


def card_debugfs_candidates(card, filename, debugfs_root="/sys/kernel/debug/dri"):
    """Returns ordered candidate debugfs paths for <filename> on the given card."""
    return [os.path.join(d, filename) for d in card_debugfs_dirs(card, debugfs_root=debugfs_root)]


def card_vram_debugfs_candidates(card=None, debugfs_root="/sys/kernel/debug/dri"):
    """Returns ordered VRAM debugfs paths for the given card."""
    out = []
    for d in card_debugfs_dirs(card, debugfs_root=debugfs_root):
        for name in ("ttm_vram", "vram_mm", "gem_objects", "gpuva"):
            out.append(os.path.join(d, name))
    return out


def find_card_hwmon_dir(card=None, drm_root="/sys/class/drm"):
    """
    Finds the Nouveau hwmon directory strictly scoped to `card`.
    Never falls back to non-Nouveau DRM cards (e.g. Intel i915 on Optimus).
    """
    if card is not None:
        pat = os.path.join(card.sysfs_dir, "hwmon", "hwmon*")
        candidates = sorted(glob.glob(pat))
        for p in candidates:
            name = (read_sysfs(os.path.join(p, "name")) or "").strip().lower()
            if name == "nouveau":
                return p
        # If name file was omitted in a minimal mock, still only accept inside card's own sysfs_dir
        for p in candidates:
            name = read_sysfs(os.path.join(p, "name"))
            if name is None:
                return p
        return None

    # No card discovered (e.g. mocked test or unloaded driver): strictly require name == "nouveau"
    for pat in (
        os.path.join(drm_root, "card0", "device", "hwmon", "hwmon*/"),
        os.path.join(drm_root, "card*", "device", "hwmon", "hwmon*/"),
    ):
        for p in sorted(glob.glob(pat)):
            if (read_sysfs(os.path.join(p, "name")) or "").strip().lower() == "nouveau":
                return p
    return None


def _pcie_gen_label(speed_str):
    if not speed_str:
        return ""
    if "2.5" in speed_str:
        return " (Gen1)"
    if "5.0" in speed_str:
        return " (Gen2)"
    if "8.0" in speed_str:
        return " (Gen3)"
    if "16.0" in speed_str:
        return " (Gen4)"
    if "32.0" in speed_str:
        return " (Gen5)"
    return ""


def read_card_pcie_link(card):
    """
    Reads current and max PCIe link speed/width for `card`.
    Returns (cur_str, max_str) or (None, None) if unavailable or D3cold-suspended.
    """
    if card is None or is_card_runtime_suspended(card):
        return None, None
    dev_path = card.pci_dir if os.path.isdir(card.pci_dir) else card.sysfs_dir
    cur_spd = read_sysfs(os.path.join(dev_path, "current_link_speed"))
    cur_wid = read_sysfs(os.path.join(dev_path, "current_link_width"))
    max_spd = read_sysfs(os.path.join(dev_path, "max_link_speed"))
    max_wid = read_sysfs(os.path.join(dev_path, "max_link_width"))
    if cur_spd and cur_wid:
        cur_str = f"{cur_spd.replace(' PCIe', '')}{_pcie_gen_label(cur_spd)} x{cur_wid}"
        max_str = (
            f"{max_spd.replace(' PCIe', '')}{_pcie_gen_label(max_spd)} x{max_wid}"
            if (max_spd and max_wid)
            else ""
        )
        return cur_str, max_str
    return None, None


def is_snapshot_fresh(snapshot_path="/run/nouveau/status", max_age_sec=15.0):
    """Returns True if the daemon snapshot exists and was updated within max_age_sec."""
    try:
        return (time.time() - os.path.getmtime(snapshot_path)) < max_age_sec
    except OSError:
        return False


def snapshot_matches_card(status_dict, card):
    """
    Returns True if the daemon /run/nouveau/* snapshot belongs to `card`.
    Returns True for legacy snapshots without card/pci_bdf metadata so upgrades
    before daemon restart stay seamless.
    """
    if card is None or not status_dict:
        return True
    snap_bdf = status_dict.get("pci_bdf", "").strip().lower()
    snap_card = status_dict.get("card", "").strip().lower()
    if not snap_bdf and not snap_card:
        return True
    if snap_bdf and card.bdf and snap_bdf == card.bdf.lower():
        return True
    if snap_card and card.card and snap_card == card.card.lower():
        return True
    return False


def parse_pstates_text(raw, labels=None):
    """
    Parses Nouveau debugfs pstate content into (states_dict, active_state_id, live_clock).
    Handles cstep min-max clock ranges (e.g. 'core 162-712 MHz') using the max clock as primary.
    """
    if not raw:
        return {}, None, None

    label_map = PSTATE_LABELS if labels is None else labels
    states = {}
    active_state_id = None
    live_clock = None

    for line in raw.splitlines():
        line_str = line.strip()
        if not line_str:
            continue

        if line_str.startswith(("AC:", "DC:", "none:", "--:")):
            m_live = re.match(
                r"(?:AC|DC|none|--):\s*core\s+(?:(\d+)-)?(\d+)\s*MHz"
                r"(?:\s*shader\s+(?:(\d+)-)?(\d+)\s*MHz)?"
                r"\s*memory\s+(?:(\d+)-)?(\d+)\s*MHz",
                line_str,
            )
            if m_live:
                core = int(m_live.group(2))
                shader = int(m_live.group(4)) if m_live.group(4) else core * 2
                mem = int(m_live.group(6))
                live_clock = {"core": core, "shader": shader, "memory": mem, "raw": line_str}
            continue

        m_state = re.match(
            r"(\w+):\s*core\s+(?:(\d+)-)?(\d+)\s*MHz"
            r"(?:\s*shader\s+(?:(\d+)-)?(\d+)\s*MHz)?"
            r"\s*memory\s+(?:(\d+)-)?(\d+)\s*MHz(.*)",
            line_str,
        )
        if m_state:
            st_id = m_state.group(1)
            core_min = int(m_state.group(2)) if m_state.group(2) else None
            core = int(m_state.group(3))
            shader = int(m_state.group(5)) if m_state.group(5) else core * 2
            mem_min = int(m_state.group(6)) if m_state.group(6) else None
            mem = int(m_state.group(7))
            flags = m_state.group(8).strip() if m_state.group(8) else ""

            is_active = "*" in flags
            if is_active:
                active_state_id = st_id

            entry = {
                "id": st_id,
                "core": core,
                "shader": shader,
                "memory": mem,
                "flags": flags,
                "active": is_active,
                "label": label_map.get(st_id, "Performance Level"),
            }
            if core_min is not None:
                entry["core_min"] = core_min
            if mem_min is not None:
                entry["memory_min"] = mem_min
            states[st_id] = entry

    if not active_state_id and live_clock:
        for st_id, s in states.items():
            if s["core"] == live_clock["core"] and s["memory"] == live_clock["memory"]:
                active_state_id = st_id
                s["active"] = True
                break

    return states, active_state_id, live_clock


def parse_cstates_text(raw):
    """
    Parses Nouveau debugfs cstate output for the current P-state.

    Kernel format:
        mode: auto
        pstate: 0f
        * cstate 2: core 590 MHz voltage 912.500 mV
          cstate 1: core 550 MHz voltage 875.000 mV

    Manual mode adds 'requested: <id>'; missing voltage tables print
    'voltage unknown'. Returns a dict with mode, requested, pstate,
    cstates (sorted ascending by core clock, voltage, id), and active_id.
    """
    result = {
        "mode": None,
        "requested": None,
        "pstate": None,
        "cstates": [],
        "active_id": None,
    }
    if not raw:
        return result

    by_id = {}
    active_id = None
    for line in raw.splitlines():
        s = line.strip()
        if not s:
            continue
        low = s.lower()
        if low.startswith("mode:"):
            mode = s.split(":", 1)[1].strip().lower()
            if mode in ("auto", "manual"):
                result["mode"] = mode
            continue
        if low.startswith("requested:"):
            val = s.split(":", 1)[1].strip()
            if val.isdigit():
                result["requested"] = int(val)
            continue
        if low.startswith("pstate:"):
            val = s.split(":", 1)[1].strip().lower()
            result["pstate"] = None if val in ("", "none") else val
            continue

        m = re.match(
            r"^(\*)?\s*cstate\s+(\d+):\s*core\s+(\d+)\s*MHz\s+voltage\s+"
            r"(?:(\d+(?:\.\d+)?)\s*mV|(\w+))\s*$",
            s,
            re.IGNORECASE,
        )
        if m:
            cid = int(m.group(2))
            core = int(m.group(3))
            voltage = float(m.group(4)) if m.group(4) is not None else None
            active = bool(m.group(1))
            by_id[cid] = {
                "id": cid,
                "core": core,
                "voltage_mv": voltage,
                "active": active,
            }
            if active:
                active_id = cid

    result["cstates"] = sorted(
        by_id.values(),
        key=lambda e: (
            e["core"],
            e["voltage_mv"] if e["voltage_mv"] is not None else -1.0,
            e["id"],
        ),
    )
    result["active_id"] = active_id
    return result
