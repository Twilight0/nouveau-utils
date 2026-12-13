# nouveau-utils Agent Instructions

## Mandatory Pre-Commit Rule: Arch Linux PKGBUILD Checksums

**ALWAYS update `PKGBUILD` checksums (and `.SRCINFO`) before committing** any change to a packaged file (`nouveau-dynclockd.conf`, `nouveau-dynclockd.py`, `nouveau-dynclockd.service`, `nouveau-ctrl`, `nouveau-tui`, `apps.conf.sample`, `nouveau-recover`, `nouveau-recover.service`, `99-nouveau-recover.rules`).

GitHub Actions runs `makepkg` on every push to `master` — if `sha256sums` in [`PKGBUILD`](PKGBUILD) are stale, the **Build Arch Linux Package (`.pkg.tar.zst`)** CI job will fail with:
`ERROR: One or more files did not pass the validity check!`

Run before committing:

```bash
updpkgsums
makepkg --printsrcinfo > .SRCINFO
```

## Verification Before Pushing

```bash
make check
```
