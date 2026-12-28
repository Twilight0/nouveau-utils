# Changelog

All notable changes to `nouveau-utils` are documented in this file.

## [2.9.2] - 2026-12-28

### Fixed
- **Periodic Display Mode Refresh (`nouveau-dynclockd.py`)**: Added a low-frequency 15 s fallback refresh (`DISPLAY_STATE_REFRESH_SEC = 15.0`) when reading `debugfs/dri/*/state` so RandR refresh-rate/mode switches (such as `60 Hz → 120 Hz` via `qdispconfig`/`xrandr`, which do not emit a kernel `drm` uevent) update `display_refresh_hz` and `display_clock_khz` in `/run/nouveau/status` without reintroducing per-tick `drm_modeset_lock_all()` stalls.
- **Tests**: Added assertion confirming forced refresh updates cached `60 Hz` display info to `120 Hz` (`28/28` tests passing).

## [2.9.1] - 2026-12-28

### Fixed
- **Stale `/run/nouveau` Snapshot Bypass (`nouveau_gpu.py`, `nouveau-ctrl`, `nouveau-tui`)**: Added `is_snapshot_fresh(snapshot_path="/run/nouveau/status", max_age_sec=15.0)` so `nouveau-ctrl` and `nouveau-tui` ignore stale `/run/nouveau/{status,pstate,clients}` snapshots older than 15 seconds and fall through to live debugfs/sysfs when `nouveau-dynclockd` is stopped (`#57`).
- **Direct Debugfs `set` When Daemon Is Stopped (`nouveau-ctrl`)**: `nouveau-ctrl set <pstate>` now writes directly to debugfs when `nouveau-dynclockd` is inactive instead of auto-restarting the daemon (which previously reverted manual pstate locks back to `324 MHz` after ~8 seconds, `#57`).
- **Tests**: Added unit test coverage for `is_snapshot_fresh()` (`28/28` tests passing).

### Documentation
- Added public funding links (`.github/FUNDING.yml` and `README.md` `## Support` section).

## [2.9.0] - 2026-12-28

### Added
- **Load-Based C-State Selection Within Active P-State (`nouveau-dynclockd`, `nouveau_gpu.py`)**:
  - Based on `0001_cstate_load_selection.patch` by `@Youssef3mk` (paired with `nouveau-dkms` `v3.2.0-rc2` `/sys/kernel/debug/dri/*/cstate`).
  - Parses kernel `cstate` debugfs tables (`parse_cstates_text()`), maps `GR`/`FB` engine load from `gpu_busy_detail` (ignoring video decode/encode and copy engines) across available cstates with configurable thresholds (`CSTATE_AUTO`, `CSTATE_LOW_THRESHOLD`, `CSTATE_HIGH_THRESHOLD`, `CSTATE_HYSTERESIS`, `CSTATE_STEP_DOWN_DELAY` — immediate step-up, 2.5 s delayed step-down), and publishes `cstate_*` fields to `/run/nouveau/status`.
  - Completely safe no-op on kernels without `/sys/kernel/debug/dri/*/cstate`, on Fermi GPUs (empty cstate list), and while Optimus dGPUs are runtime-suspended (`D3cold`, caching the cstate table to avoid resetting autosuspend timers).

### Fixed
- **Local `nouveau_gpu.py` Import Precedence**: Append `/usr/share/nouveau-utils` and `/usr/local/share/nouveau-utils` as fallbacks after the script's own directory in `nouveau-dynclockd.py`, `nouveau-ctrl`, and `nouveau-tui`, so local development trees and unit tests always import the in-tree `nouveau_gpu.py` rather than an older system-installed copy.
- **Tests**: Added full unit test coverage for `cstate` parsing, `GR`/`FB` load filtering, hysteresis, `CSTATE_STEP_DOWN_DELAY`, `apply_auto_cstate()`, and config loading (`28/28` tests passing).

## [2.8.0] - 2026-12-28

### Added
- **Shared `nouveau_gpu.py` Module & Muxless / Multi-GPU Card Selector (#4)**:
  - Centralized lazy, `D3cold`-safe DRM/PCI card discovery, `name == "nouveau"` hwmon scoping (preventing Intel `i915` hwmon leaks on Optimus systems), dynamic GPU chipset naming (`lspci` when active, `/usr/share/hwdata/pci.ids` fallback when runtime-suspended), and per-card debugfs resolution (`dri/<bdf>`, `dri/<index>`, `dri/*/name`) across `nouveau-ctrl`, `nouveau-tui`, and `nouveau-dynclockd.py`.
  - Added `nouveau-ctrl cards` (alias `list`), `-c`/`--card <cardN|index|PCI-BDF>`, `NOUVEAU_CARD` env var, `nouveau-tui --card` + `[g]` interactive GPU selector modal, and `CARD=auto` in `/etc/nouveau-dynclockd.conf`.
  - Auto-creates `/run/nouveau` before writing `mode` in `nouveau-ctrl` and `nouveau-tui`.
- **Opt-In Persistent P-State Lock Across Reboots (#3)**:
  - Added `nouveau-ctrl set <state|auto> --persist` (`LOCKED_STATE=` in `/etc/nouveau-dynclockd.conf`), preserving thermal throttling and battery cap protection while locked.
- **Unprivileged Sysfs Telemetry, `D3cold` Safety, `NvDynClkGov` Coexistence & `cstep` Range Parsing**:
  - Reads unprivileged `gpu_clock`, `gpu_clock_measured`, `gpu_pstate`, `gpu_busy_percent`, and `gpu_busy_signals` sysfs nodes exposed by `nouveau-dkms`.
  - Guards all telemetry/PCIe probes against waking runtime-suspended (`D3cold`) Optimus dGPUs.
  - Detects in-kernel `NvDynClkGov` (module config param or Maxwell 1 default) and yields automatic P-state writes to run in telemetry-only mode unless manually locked.
  - Parses `cstep` clock ranges (e.g. `core 162-712 MHz`) using the maximum frequency as primary.

### Changed & Fixed
- **License**: Relicensed userspace tools and packaging metadata under MIT (`LICENSE`).
- **Tests**: Isolated legacy `test_120hz_display_floor_and_debugfs_state_parsing` and `test_v260_skip_smm_fan_and_fast_vram_power_snapshot` from real host `/sys/class/drm` and `/sys/kernel/debug/dri` so all `27/27` tests pass cleanly on real Nouveau/Optimus hardware as well as GPU-less CI.

## [2.7.0] - 2026-12-13

### Fixed
- **Eliminate Per-Second ACPI EC & DRM Modeset-Lock Stalls (`nouveau-dynclockd`)**:
  - Added a non-blocking stdlib `AF_NETLINK` (`NETLINK_KOBJECT_UEVENT=15`) `UeventMonitor` listening for `SUBSYSTEM=power_supply` and `SUBSYSTEM=drm`, eliminating per-second `/sys/class/power_supply/ADP0/online` reads (`~102 ms` Dell XPS L702X ACPI EC/SMM stalls) and per-second `/sys/kernel/debug/dri/0/state` reads (`drm_modeset_lock_all()` contention with 120 Hz compositor page-flips).
  - Filtered out peripheral `power_supply` devices with `scope=Device` (such as Bluetooth game controllers).
  - Scoped legacy `get_monitored_app_ticks()` fallback to active DRM client PIDs from `/sys/kernel/debug/dri/*/clients` instead of scanning all `/proc` PIDs (`~42–65 ms → <1 ms`).
- **Eliminate Stale First-Pass `nouveau-ctrl status` After P-State Change (`nouveau-dynclockd`, `nouveau-ctrl`, `nouveau-tui`)**:
  - `nouveau-dynclockd` now records nanosecond `mode_mtime_ns` in `/run/nouveau/status` after applying `/run/nouveau/mode` and refreshing `/run/nouveau/pstate`.
  - `nouveau-ctrl` and `nouveau-tui` wait for `status` acknowledgment (`mode_mtime_ns` + matching `mode`, with backwards-compatible fallback for older running daemons and a 10 s staleness guard when stopped), preventing mid-iteration `mtime` races and short-timeout stale reads on the first `status` pass.

### Changed
- **Tests**: Added `test_first_pass_status_waits_for_daemon_mode_ack` and `test_uevent_power_scope_and_cached_display_state` in `tests/test_nouveau_utils.py` (`17/17` passing).
- **Docs**: Updated `TODO.md` with GF106M benchmark targets and `nouveau-dkms` PR #59 follow-ups.

## [2.6.0] - 2026-12-05

### Fixed
- **Eliminate SMM Desktop & Audio Stalls (`nouveau-ctrl`, `nouveau-tui`)**:
  - Skip scanning slow x86 SMM platform hwmon drivers (`dell_smm`, `i8k`) by default during routine telemetry reads (polling `dell_smm/fan1_input` stalled all CPU cores for `~503 ms`, pausing audio playback and freezing the desktop). Added opt-in `--smm-fan` flag for `status`, `set`, `watch`, and `nouveau-tui`.
  - Added GPU hwmon discovery fallback across `/sys/class/drm/card*/device/hwmon/hwmon*/` (`name == "nouveau"`).
- **Eliminate Unnecessary `journalctl`, `sudo`, and ACPI Sysfs Blocking**:
  - `get_vram_data()` now checks fresh `/run/nouveau/vram` and `pstate` `VRAM:` accounting first, skipping `journalctl -k -b 0` and 6× `sudo -n cat` debugfs probes when already available, and caching fallback `journalctl`/`dmesg` total VRAM in memory.
  - `get_power_source()` now uses fresh `/run/nouveau/status` (`power_source`) before polling `/sys/class/power_supply/` (`~101 ms` ACPI EC read).
  - Switched `read_debugfs_file()` fallback in `nouveau-tui` to non-interactive `sudo -n /bin/cat`.

### Changed
- **Parallel Telemetry Collection (`nouveau-ctrl`, `nouveau-tui`)**:
  - Execute independent probes in `nouveau-ctrl cmd_status()` and `nouveau-tui refresh_data()` concurrently via `ThreadPoolExecutor`, reducing `nouveau-ctrl status` latency from `~1.43 s` to sub-100 ms.
- **Tests**: Added `test_v260_skip_smm_fan_and_fast_vram_power_snapshot` in `tests/test_nouveau_utils.py`.

## [2.5.0] - 2026-12-03

### Added
- **Per-client VRAM / GTT telemetry via DRM `fdinfo` (`nouveau-ctrl`, `nouveau-tui`)**:
  - Parse `/proc/<pid>/fdinfo/*` (`drm-total-vram`, `drm-resident-vram`, `drm-total-gtt`) exposed by `nouveau-dkms` 3.1.0+, deduplicating shared `drm-client-id` file descriptors per PID, with graceful fallback on older kernels.
- **Estimated board wattage ($P_{\text{est}}$) & live ASCII sparklines (`nouveau-ctrl watch`, `nouveau-tui`)**:
  - Added P-state wattage estimation (`03`: ~4.2 W, `07`: ~8.5 W, `0a`: ~19.5 W, `0f`: ~38.0 W, `10`: ~46.5 W) and rolling Unicode block sparklines (` ▂▃▄▅▆▇█`) for temperature, core clock, estimated power, and hardware GPU busyness (`gpu_busy_percent`).
- **Tests**: Added `test_v250_fdinfo_sparkline_power_and_battery_cap` in `tests/test_nouveau_utils.py`.

### Changed
- **Battery `07` cap & AC/DC PCIe status alignment (`nouveau-dynclockd.py`, `nouveau-ctrl`, `nouveau-tui`)**:
  - Clearly surface kernel & daemon battery `07` capping (`PCIe Gen1 2.5 GT/s`) vs AC (`07+ unlocked — PCIe Gen2 5.0 GT/s`), matching `nouveau-dkms` 3.1.0, and enforce `battery_throttled` during manual lock requests (`0a`/`0f`/`10` -> `07`).

## [2.4.1] - 2026-11-29

### Added
- **CLI & TUI configuration for hardware busyness & 2D load state**:
  - Added `nouveau-ctrl set_busy_threshold <high> [low]` and `nouveau-ctrl set_load_2d_state <07|0a|0f>`.
  - Added `[b]` (Busy High %) prompt and `[l]` (2D Load State cycle) hotkeys plus status display in `nouveau-tui`.
- **Tests**: Added `test_v241_busy_threshold_defaults_and_cli` in `tests/test_nouveau_utils.py`.

### Changed
- **Smarter default thresholds (`nouveau-dynclockd.py` / `nouveau-dynclockd.conf`)**: Raised default `BUSY_HIGH_THRESHOLD` from `45%` to `75%` and `UPCLOCK_3D_CONFIRM_POLLS` from `2` to `3` to prevent routine 2D desktop/browser spikes from triggering unnecessary `07 <-> 0f` memory reclocks.

## [2.4.0] - 2026-11-29

### Added
- **Hardware-native `PPWR` sysfs utilization scaling (`nouveau-dynclockd.py`)**: Read `/sys/class/drm/card*/device/gpu_busy_detail` (`gr`, `fb`, `vdec`, `ce`) and `gpu_busy_percent` exposed by `nouveau-dkms` 3.0.0+ (`0x10a504..0x10a54c`), replacing `/proc` CPU-tick scanning (`get_monitored_app_ticks()`) on supported kernels.
- **Configurable 2D/browser load state & hardware thresholds (`nouveau-dynclockd.conf`)**: Added `BUSY_LOW_THRESHOLD` (default `5%`), `BUSY_HIGH_THRESHOLD` (default `45%` GR / `50%` FB for automatic scale-up to `0f`), and `LOAD_2D_STATE` (`07`, `0a`, or `0f`, default `07`) for high-resolution 2D/browser workloads (resolves #2).
- **Telemetry snapshot fields**: Publish `gpu_busy_percent` and `gpu_busy_detail` in `/run/nouveau/status`.

### Changed
- **Legacy `/proc` fallback**: Automatically fall back to `get_monitored_app_ticks()` on kernels without `gpu_busy_percent` sysfs support; added `firefox-esr` to `MONITORED_APPS` for legacy kernels (PR #1).

## [2.3.1] - 2026-11-27

### Fixed
- **Safe DRM client teardown (`nouveau-recover`)**: Skip PID 1 (`systemd`) and `systemd-logind` when terminating processes holding `/dev/dri/card*` or `/dev/dri/renderD*` before unloading `nouveau`. Both services hold DRM file descriptors for session master handover and must not be signaled during GPU recovery.
- **Tests**: Added regression assertion in `tests/test_nouveau_utils.py` verifying `nouveau-recover` excludes PID 1, `systemd`, and `systemd-logind`.

## [2.3.0] - 2026-11-27

### Added
- **Opt-in wedged-GPU auto-recovery (`nouveau-recover`, `nouveau-recover.service`, `99-nouveau-recover.rules`)**: Responds to `WEDGED=rebind` uevents emitted by `nouveau-dkms` by stopping the display manager and DRM holders, unbinding `vtconsole`, reloading `nouveau` (with PCI unbind/rebind fallback), and restoring the desktop. **Disabled by default** (`AUTO_RECOVER=false`) because it is targeted at driver/Mesa development environments rather than regular users.
- **CLI recovery controls (`nouveau-ctrl recover`)**: Added `nouveau-ctrl recover [status|enable|disable|on|off|now]` and an `Auto-Recover` status line in `nouveau-ctrl status`.
- **TUI recovery visibility & toggle (`nouveau-tui`)**: Added `Auto-Recover (Dev)` status row in Tab 3 (Telemetry) and the `w` hotkey to toggle `/etc/nouveau-recover.conf`.
- **Tests & Documentation**: Added unit tests verifying default-off behavior and config toggling across `nouveau-recover`, `nouveau-ctrl`, and `nouveau-tui`; documented `nouveau-dkms` module options in `README.md`.

## [2.2.5] - 2026-11-24

### Fixed
- **Post-S3 suspend/resume reclocking stall (`nouveau-dynclockd.py`)**: After S3 resume, Nouveau's debugfs `pstate` node can report `info.pstate == -1` (omitting the `*` active-state marker), causing `get_current_pstate()` to return `None`. Removed the truthy guard (`if current_hardware_state and ...`) in both the manual lock and auto governor loops so `nouveau-dynclockd` re-applies the target pstate and restores hardware state tracking.
- **Tests**: Added `test_no_truthy_guard_on_current_hardware_state` regression test in `tests/test_nouveau_utils.py`.

## [2.2.4] - 2026-11-01

### Changed & Fixed
- Raise default `INTERRUPT_THRESHOLD` from `250` to `1000` IRQs/s to avoid false-positive DDR3 memory reclocking and PCIe link renegotiations during routine 2D desktop usage.
- Query active CRTC modes via debugfs atomic state instead of opening `/dev/dri/card0` on every polling tick.
- Add PCIe link protection (`init_pcie_link_protection`) and live config-space self-healing (`check_and_heal_pcie_config`) for BARs, MSI, Command register, and Fermi MSI edge latch (`0x704`).
- Decouple `nouveau-dkms` from hard `depends` to `optdepends` in Arch `PKGBUILD`.

## [2.2.3] - 2026-10-27

### Fixed
- De-bounce interrupt load detection on 120Hz/144Hz displays.

## [2.2.2] - 2026-10-26

### Changed
- Remove forced Blender state and allow pure dynamic governor scaling.

## [2.2.1] - 2026-10-26

### Changed
- Packaging and code separation.

## [2.2.0] - 2026-10-26

### Added
- Standalone `nouveau-utils` repository layout, zero-stutter vblank memory reclocking, zero-sudo governor, and packaging pipelines (Arch, Debian/Ubuntu, Fedora/RPM).
