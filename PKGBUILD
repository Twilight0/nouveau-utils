# Maintainer: Twilight0 <https://github.com/Twilight0>
pkgname=nouveau-utils
pkgver=2.9.0
pkgrel=1
pkgdesc="Userspace dynamic frequency governor, CLI management tool, and interactive TUI for Nouveau"
arch=('any')
url="https://github.com/Twilight0/nouveau-utils"
license=('MIT')
depends=('python')
optdepends=(
  'nouveau-dkms: out-of-tree dynamic reclocking DKMS module'
  'nouveau-cachyos-lts-v2: prebuilt reclocking module for linux-cachyos-lts-v2'
)
provides=('nouveau-utils')
backup=('etc/nouveau-dynclockd.conf')
source=(
  "nouveau-dynclockd.conf"
  "nouveau-dynclockd.py"
  "nouveau-dynclockd.service"
  "nouveau-ctrl"
  "nouveau-tui"
  "nouveau_gpu.py"
  "apps.conf.sample"
  "nouveau-recover"
  "nouveau-recover.service"
  "99-nouveau-recover.rules"
)
sha256sums=('6aca9197a65927ed7ae0874e8908d7306a6b9f7f1f92a4f122cfd6bd6340ce97'
            'e9d7ef0c27a8de2762579319917edbec78af06f31d2ed88f411fefe33c76b4e0'
            '87f698b1de37689cb3889bfae916ceaba1caca634ab6a653b1602bda613b20e4'
            '55e7afa854df01447802a2449cd3f1625672c40d80ccbdc92b1f2ce1f8a8cf8f'
            'dc47b1f597694e029fc44caaccb782c5f400ac47751e5571552a41ae837f2971'
            'ad28debb6f98c60ac94384dd898d1c7b86f31f9365280e30def6ab39fdd3f8d3'
            'e5564d33b86b27af9cb46b2bfc26b4d09e222654f2f887522a2fa9426dae8fea'
            '51c64c395dfdb89d7ea5c2c470d24505f056deddf4cbab2c5b7b39178a8d7c4d'
            '63c8d6185a31cf5d31410cfd52e4b0d749e0f931bf3c042f8cc4b5d6f9912cba'
            '9c4bb66b5398365a88cbaf2856274b4c118b7859fdda1307b090223e6aa72946')

package() {
  # Configurations
  install -Dm644 "${srcdir}/nouveau-dynclockd.conf" "${pkgdir}/etc/nouveau-dynclockd.conf"
  install -d "${pkgdir}/etc/nouveau-dynclockd.d"
  install -Dm644 "${srcdir}/apps.conf.sample" "${pkgdir}/etc/nouveau-dynclockd.d/apps.conf.sample"

  # Systemd services & udev rules
  install -Dm644 "${srcdir}/nouveau-dynclockd.service" "${pkgdir}/usr/lib/systemd/system/nouveau-dynclockd.service"
  install -Dm644 "${srcdir}/nouveau-recover.service" "${pkgdir}/usr/lib/systemd/system/nouveau-recover.service"
  install -Dm644 "${srcdir}/99-nouveau-recover.rules" "${pkgdir}/usr/lib/udev/rules.d/99-nouveau-recover.rules"

  # Binaries & shared library
  install -Dm755 "${srcdir}/nouveau-ctrl" "${pkgdir}/usr/bin/nouveau-ctrl"
  install -Dm755 "${srcdir}/nouveau-tui" "${pkgdir}/usr/bin/nouveau-tui"
  install -Dm755 "${srcdir}/nouveau-dynclockd.py" "${pkgdir}/usr/bin/nouveau-dynclockd.py"
  install -Dm755 "${srcdir}/nouveau-recover" "${pkgdir}/usr/bin/nouveau-recover"
  install -Dm644 "${srcdir}/nouveau_gpu.py" "${pkgdir}/usr/share/nouveau-utils/nouveau_gpu.py"
  ln -sf nouveau-dynclockd.py "${pkgdir}/usr/bin/nouveau-dynclockd"
}
