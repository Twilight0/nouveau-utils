# nouveau-utils TODO

Companion userspace dynamic frequency governor (`nouveau-dynclockd`), CLI (`nouveau-ctrl`), TUI (`nouveau-tui`), and recovery helper (`nouveau-recover`) for [`nouveau-dkms`](https://github.com/Twilight0/nouveau-dkms).

## 1. Governor Responsiveness & PowerMizer Parity (`nouveau-dynclockd`)

- [ ] **Fast Direct-to-Top Ramp-Up (`~0.25 s` at `>60%` HW Busy)**
  - *Benchmark signal (`GF106M`, 1080p `glmark2-wayland`):* The initial `build` scene dropped to `392 FPS` while `nouveau-dynclockd` was still ramping `07 -> 0f` during the first 1–2 s.
  - Match NVIDIA PowerMizer's asymmetric ramp: jump directly to top allowed P-state (`0f` / `10` on AC) within `~0.25 s` when `gpu_busy_percent > 60%`, while keeping the `5–8 s` single-step hysteresis hold-down (`0f -> 07` `<22%`, `07 -> 03` `<6%`) so brief loading screens never trigger mid-game downclocks.
- [ ] **Progressive Thermal Step-Down Ladder (`10 -> 0f -> 0a -> 07`)**
  - On shared single-blower laptops (e.g. Dell XPS L702X running `10` OC at `700/1400/900 MHz`), step down gracefully by tier (`10 -> 0f` at `78 °C`, `0f -> 0a` at `82 °C`, `0a -> 07` at `86 °C`) instead of abrupt jumps.
- [ ] **Multi-Monitor VBlank Skew Detection**
  - Detect active dual-head / mismatched-refresh CRTCs so `nouveau-dynclockd` can optionally hold a stable P-state when monitors lack a common VBlank window (preventing horizontal glitch bands on hotplugged secondary outputs).

## 2. Multi-Generation & Optimus Support

- [x] **Optimus Runtime-PM (`D3cold`) Safe Polling**
  - Check `/sys/class/drm/card*/device/power/runtime_status` before polling `pstate`/`hwmon`/`gpu_busy_*` so `nouveau-dynclockd`, `nouveau-ctrl`, and `nouveau-tui` never wake a runtime-suspended Optimus dGPU (`GF108M`, `GF119M`, `GK104M`).
- [ ] **Tesla (`G80`–`GT21x`), Kepler (`GK104`–`GK208`) & Maxwell 1 (`GM107`–`GM108`) Support**
  - Extend P-state discovery, boost-level awareness (`NvBoost`), and per-SKU quirk testing (`G84`, `GT216`, `GK107`, `GM107`) beyond Fermi.

## 3. Companion Tools

- [ ] **Firmware Extractor (`nouveau-extract-fw`)**
  - Helper script to extract PureVideo HD (`VP4` `nv98_fuc084/085/086`) and Kepler/Maxwell `MSENC` firmware from official NVIDIA packages into `/lib/firmware/nouveau/`.
- [ ] **3D Vision Integration**
  - Keep USB IR emitter kernel driver and VBlank sync decoupled in [`nouveau-3dvision`](https://github.com/Twilight0/nouveau-3dvision), with optional `nouveau-dynclockd` detection so 120 Hz stereo sessions automatically enforce the `>= 07` (`405 MHz` `dispclk`) floor.

## 4. Telemetry & CLI Updates (`nouveau-dkms` PR #59 Follow-Ups)

- [x] **Fix Stale First-Pass Status Read After Setting a P-State (`nouveau-ctrl status`)**
  - Fixed the mid-iteration `/run/nouveau/pstate` mtime race and short wait timeout: `nouveau-dynclockd.py` now records nanosecond `mode_mtime_ns` in `/run/nouveau/status` after applying `/run/nouveau/mode`, and `nouveau-ctrl` / `nouveau-tui` wait for `status` acknowledgment (`mode_mtime_ns` + `mode`, with backwards-compatible fallback for older running daemons). Verified with regression test (`16/16` tests passing).
- [x] **Adopt New Unprivileged Sysfs Telemetry (`gpu_clock`, `gpu_clock_measured`, `gpu_pstate`, `gpu_busy_signals`)**
  - Implemented unprivileged sysfs fallback & telemetry (`gpu_clock`, `gpu_clock_measured`, `gpu_pstate`, `gpu_busy_percent`, `gpu_busy_signals`) in `nouveau-ctrl` (plus `cstep` `min-max` clock-range parsing fix for `nouveau-dkms#60` in `nouveau-ctrl` and `nouveau-tui`).
- [x] **Coexistence / Detection for In-Kernel Governor (`NvDynClkGov`)**
  - `nouveau-dynclockd` detects `NvDynClkGov` via `/sys/module/nouveau/parameters/config` (and Maxwell 1 PCI device ID default) and yields auto P-state writes into telemetry-only coexistence mode; `nouveau-ctrl status` reports coexistence status.
- [x] **Opt-In Persistent Lock Across Reboots (`LOCKED_STATE=` / `nouveau-ctrl set <state> --persist`)**
  - Implemented `LOCKED_STATE=` in `/etc/nouveau-dynclockd.conf` and `--persist` on `nouveau-ctrl set <state|auto>` (`nouveau-utils#3`), while preserving thermal and battery safety caps.
