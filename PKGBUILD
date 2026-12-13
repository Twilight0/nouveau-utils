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
sha256sums=('8dc49be8947398b14bc62b469787b0ba7287b3d3e5d1c28571f09d7e6f150dcc'
            'd286e63c44683a81795d7f795dc463dcc53b5d47b5ef7b405bf159615b0030b9'
            '87f698b1de37689cb3889bfae916ceaba1caca634ab6a653b1602bda613b20e4'
            '4b90328b3365a91fd75a411e76f0ec974a6e2112e54d3684764d471b65c21c15'
            '5c4b586d7f947d7c33b3a6fd88a15c25cf129276e285a39113f49753878ee483'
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
