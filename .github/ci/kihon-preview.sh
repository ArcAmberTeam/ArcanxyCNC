#!/bin/bash
# Publish only CI-built files. The preview host pulls them without granting CI SSH access.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${BUILD_SHA:-} =~ ^[a-f0-9]{40}$ ]]
export DEBIAN_FRONTEND=noninteractive
# Installing desktop packages in CI must not start a display manager.
printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d
chmod 755 /usr/sbin/policy-rc.d
apt-get update
apt-get install -y --no-install-recommends ca-certificates curl xz-utils python3 xvfb xauth \
  lightdm xfce4-session dbus-user-session desktop-file-utils \
  libgtk-3-0t64 libnss3 libasound2t64 libgbm1 libnotify4 libxss1 libxtst6 libdrm2 libxkbcommon0
bash .github/ci/setup-desktop-node.sh
mkdir -p /tmp/preview /tmp/agent
cp app/desktop/web/package{,-lock}.json /tmp/preview/
cp tools/desktop-preview/__main__.py /tmp/agent/
python3 -m zipapp /tmp/agent -o /output/preview.pyz
cd /tmp/preview
npm ci --ignore-scripts --no-audit --no-fund
tar -xzf /workspace/input/desktop-artifacts/manual-control-desktop.tar.gz
cd linux-unpacked
../node_modules/.bin/asar extract resources/app.asar resources/app
test -x betterlinuxcnc-desktop
test -s resources/app/node_modules/node-pty/build/Release/pty.node
test -s resources/app/dist-electron/electron/main.js
test -s resources/app/dist/index.html
# Ignore build timestamps so an unchanged runtime can be reused across pushes.
tar --sort=name --mtime=@0 --owner=0 --group=0 -czf /output/runtime.tar.gz \
  --exclude='./resources/app.asar*' --exclude='./resources/app/dist' \
  --exclude='./resources/app/dist-electron' --exclude='./resources/app/package.json' .
tar -czf /output/desktop.tar.gz resources/app/{dist,dist-electron,package.json}
sha256sum /output/runtime.tar.gz | cut -d' ' -f1 > /output/RUNTIME_SHA256
printf '%s\n' "$BUILD_SHA" > /output/SOURCE_COMMIT
python3 -I /output/preview.pyz verify /output

# The one-time installer includes an offline first boot. Updates stay unprivileged.
src=/workspace/tools/desktop-preview/packaging
pkg=/tmp/preview-package
deb=/output/arcanxy-kihon-preview.deb
install -Dm755 "$src/preinst" "$pkg/DEBIAN/preinst"
sed "s/^Version: 1.0$/Version: 1.0+git${BUILD_SHA:0:12}/" "$src/control" > "$pkg/DEBIAN/control"
install -Dm644 "$src/99-arcanxy-kihon.conf" "$pkg/etc/lightdm/lightdm.conf.d/99-arcanxy-kihon.conf"
install -Dm644 "$src/arcanxy-kihon.desktop" "$pkg/etc/xdg/autostart/arcanxy-kihon.desktop"
install -Dm644 -t "$pkg/usr/lib/arcanxy-kihon" /output/{preview.pyz,SOURCE_COMMIT,RUNTIME_SHA256,desktop.tar.gz,runtime.tar.gz}
dpkg-deb --root-owner-group -Znone --build "$pkg" "$deb"

# Exercise Debian's installer and real LightDM parser without starting a seat.
if dpkg -i "$deb" > /tmp/preview-install.log 2>&1; then
  echo "An absent preview account was accepted" >&2
  exit 1
fi
grep -F 'A non-root linuxCNC desktop account is required.' /tmp/preview-install.log
test ! -e /etc/lightdm/lightdm.conf.d/99-arcanxy-kihon.conf
useradd --create-home --user-group --shell /bin/bash linuxCNC
printf '/usr/sbin/lightdm\n' > /etc/X11/default-display-manager
dpkg -i "$deb"
dpkg -i "$deb"
desktop-file-validate /etc/xdg/autostart/arcanxy-kihon.desktop
lightdm --show-config > /tmp/preview-settings 2>&1
for option in '[Seat:seat0]' autologin-user=linuxCNC autologin-user-timeout=0 autologin-session=xfce; do
  grep -F "$option" /tmp/preview-settings
done

# Only the user service manager is substituted in this container without PID 1.
mkdir /tmp/preview-bin
cat > /tmp/preview-bin/systemctl <<'SH'
#!/bin/sh
echo "$*" >> "$HOME/service-calls"
SH
chmod 755 /tmp/preview-bin/systemctl
agent=/usr/lib/arcanxy-kihon/preview.pyz
home=/home/linuxCNC
python3 -I "$agent" login
test ! -e /root/.local/share/arcanxy-kihon
runuser -u linuxCNC -- mkdir -p "$home/.config/autostart"
printf '%s\n' '[Desktop Entry]' 'Type=Application' 'Name=ArcanxyCNC Preview' \
  "Exec=/usr/bin/python3 -I \"$home/.local/share/arcanxy-kihon/preview.pyz\" login" \
  'Terminal=false' > "$home/.config/autostart/arcanxy-kihon.desktop"
for attempt in 1 2; do
  echo "Checking preview login $attempt"
  runuser -u linuxCNC -- env PATH="/tmp/preview-bin:$PATH" DISPLAY=:93 /usr/bin/python3 -I "$agent" login
done
test ! -e "$home/.config/autostart/arcanxy-kihon.desktop"
test "$(readlink "$home/.local/share/arcanxy-kihon/current")" = "build-$BUILD_SHA"
test -x "$home/.local/share/arcanxy-kihon/current/betterlinuxcnc-desktop"
grep -F -- '--desktop-preview --fullscreen' "$home/.config/systemd/user/arcanxy-kihon.service"
grep -Fx -- '--user start arcanxy-kihon.service' "$home/service-calls"
grep -Fx -- '--user enable --now arcanxy-kihon-update.timer' "$home/service-calls"
dpkg --purge arcanxy-kihon-preview
test ! -e /etc/lightdm/lightdm.conf.d/99-arcanxy-kihon.conf
