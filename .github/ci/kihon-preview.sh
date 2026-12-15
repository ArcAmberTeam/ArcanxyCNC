#!/bin/bash
# Publish only CI-built files. The preview host pulls them without granting CI SSH access.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${BUILD_SHA:-} =~ ^[a-f0-9]{40}$ ]]
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends ca-certificates curl xz-utils python3 xvfb xauth \
  libgtk-3-0t64 libnss3 libasound2t64 libgbm1 libnotify4 libxss1 libxtst6 libdrm2 libxkbcommon0
bash .github/ci/setup-desktop-node.sh
mkdir -p /tmp/preview
cp app/desktop/web/package{,-lock}.json /tmp/preview/
python3 -m zipapp tools/desktop-preview -o /output/preview.pyz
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
