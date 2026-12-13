# Maintainer: Twilight0 <https://github.com/Twilight0>
pkgname=nouveau-utils
pkgver=2.7.0
pkgrel=1
pkgdesc="Userspace dynamic frequency governor, CLI management tool, and interactive TUI for Nouveau"
arch=('any')
url="https://github.com/Twilight0/nouveau-utils"
license=('GPL-2.0-only')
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
  "apps.conf.sample"
  "nouveau-recover"
  "nouveau-recover.service"
  "99-nouveau-recover.rules"
)
sha256sums=('4bf08365edb0bf58cecc60babb73c5b84cc696780f6a458b682e57d0d29fd85e'
            'eebefbd81bfe16cacc362d9192c5db87c0be1b44b04011bf399b7440dd6ce910'
            '87f698b1de37689cb3889bfae916ceaba1caca634ab6a653b1602bda613b20e4'
            'e5d06968060b2fcd32ede00cc0fcff5cc3482480b65bef4a2b165a7956aeefe2'
            'c76a09b821ff677400a3fce54deca0316a70f95bd6ae13c307a7a8bda209753c'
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

  # Binaries
  install -Dm755 "${srcdir}/nouveau-ctrl" "${pkgdir}/usr/bin/nouveau-ctrl"
  install -Dm755 "${srcdir}/nouveau-tui" "${pkgdir}/usr/bin/nouveau-tui"
  install -Dm755 "${srcdir}/nouveau-dynclockd.py" "${pkgdir}/usr/bin/nouveau-dynclockd.py"
  install -Dm755 "${srcdir}/nouveau-recover" "${pkgdir}/usr/bin/nouveau-recover"
  ln -sf nouveau-dynclockd.py "${pkgdir}/usr/bin/nouveau-dynclockd"
}
