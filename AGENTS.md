# nouveau-utils Agent Instructions

## 1. Mandatory Pre-Commit Rule: Arch Linux PKGBUILD Checksums

**ALWAYS update `PKGBUILD` checksums (and `.SRCINFO`) before committing** any change to a packaged file (`nouveau-dynclockd.conf`, `nouveau-dynclockd.py`, `nouveau-dynclockd.service`, `nouveau-ctrl`, `nouveau-tui`, `nouveau_gpu.py`, `apps.conf.sample`, `nouveau-recover`, `nouveau-recover.service`, `99-nouveau-recover.rules`).

GitHub Actions runs `makepkg` on every push to `master` — if `sha256sums` in [`PKGBUILD`](PKGBUILD) are stale, the **Build Arch Linux Package (`.pkg.tar.zst`)** CI job will fail with:
`ERROR: One or more files did not pass the validity check!`

Run before committing:

```bash
updpkgsums
makepkg --printsrcinfo > .SRCINFO
make check
```

## 2. Latency, SMM & Optimus `D3cold` Safety Rules

- **Never poll BIOS/SMM hwmon drivers by default:** Skip `dell_smm` / `i8k` unless the user explicitly passes `--smm-fan` (SMM calls stall the CPU for ~500 ms).
- **Never poll ACPI EC or `drm_modeset_lock_all()` in a tight loop:** Use the stdlib `AF_NETLINK` (`NETLINK_KOBJECT_UEVENT = 15`, `bind((0, 1))`) `UeventMonitor` for `power_supply` and `drm` events instead of per-second `ADP0/online` (~100 ms EC stall) or `debugfs/dri/0/state` reads.
- **Never wake a runtime-suspended Optimus dGPU (`D3cold`):** Always check `power/runtime_status == suspended` before touching `debugfs/pstate`, `hwmon`, `gpu_busy_*`, or PCIe config space.
- **Coexist cleanly with in-kernel `NvDynClkGov`:** When `NvDynClkGov` is active (module `config` param or Maxwell 1 default), yield automatic P-state writes and run in telemetry-only mode unless the user explicitly sets a manual lock.
- **Handle `cstep` clock ranges:** Always parse `min-max` ranges (e.g. `core 162-712 MHz`) using the **maximum** frequency as primary, never the minimum.

## 3. Release, Tag, AUR & File Safety

- **No stray artifacts:** Never commit `scratch/`, `tmp/`, `pkg/`, `src/`, or built `*.pkg.tar.zst` files; check `git status` before committing.
- **Tag / AUR checksum lock:** Never force-move a published tag that `~/Projects/aur-nouveau-utils` already references without immediately updating the AUR `PKGBUILD` and `.SRCINFO` `sha256sums`.
- **Verify CI & sync queue:** Confirm GitHub Actions CI is green before announcing a release, and update `TODO.md` + `/home/twilight/Projects/NOUVEAU.md` after milestones.
- **File safety:** Never delete duplicate or untracked files automatically without explicit user confirmation.
