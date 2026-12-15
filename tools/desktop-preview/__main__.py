"""Install or refresh a user-owned, offline preview from the public kihon CI job."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile


REPO = "ArcAmberTeam/ArcanxyCNC"
API = f"https://api.github.com/repos/{REPO}"
BASE = Path.home() / ".local/share/arcanxy-kihon"
CURRENT = BASE / "current"
APP = "arcanxy-kihon.service"
TIMER = "arcanxy-kihon-update.timer"
PACKAGE = Path("/usr/lib/arcanxy-kihon")
AGENT = f"/usr/bin/python3 -I {PACKAGE}/preview.pyz"
UNITS = {
    APP: """[Unit]
Description=ArcanxyCNC offline desktop preview
PartOf=graphical-session.target
ConditionEnvironment=DISPLAY
[Service]
ExecStart=%h/.local/share/arcanxy-kihon/current/betterlinuxcnc-desktop --desktop-preview --fullscreen --user-data-dir=%h/.local/share/arcanxy-kihon/profile
TimeoutStopSec=15
""",
    "arcanxy-kihon-update.service": f"""[Unit]
Description=Refresh the isolated kihon desktop
[Service]
Type=oneshot
ExecStart={AGENT} update
TimeoutStartSec=3h
UMask=0077
""",
    TIMER: """[Unit]
Description=Watch for published kihon previews
[Timer]
OnStartupSec=10s
OnUnitInactiveSec=90s
AccuracySec=3s
[Install]
WantedBy=timers.target
""",
}


#--------#
# BEGIN: PreviewDesktopSession
def systemctl(*args):
    subprocess.run(["systemctl", "--user", *args], check=True)


def start_session():
    if not os.getenv("DISPLAY"):
        return
    keys = ("DISPLAY", "XAUTHORITY", "XDG_SESSION_TYPE", "DBUS_SESSION_BUS_ADDRESS")
    systemctl("import-environment", *(key for key in keys if os.getenv(key)))
    if CURRENT.exists():
        systemctl("start", APP)
    systemctl("start", "--no-block", "arcanxy-kihon-update.service")


def install():
    if not (PACKAGE / "preview.pyz").is_file():
        raise SystemExit("Install the arcanxy-kihon-preview Debian package first.")
    config = Path.home() / ".config"
    units = config / "systemd/user"
    units.mkdir(parents=True, exist_ok=True)
    changed = False
    for name, data in UNITS.items():
        path = units / name
        if not path.exists() or path.read_text() != data:
            path.write_text(data)
            changed = True
    # Retire only the original generated entry, which shadows XDG's packaged one.
    old = config / "autostart/arcanxy-kihon.desktop"
    if old.is_file() and old.read_text() == (
        "[Desktop Entry]\nType=Application\nName=ArcanxyCNC Preview\n"
        f'Exec=/usr/bin/python3 -I "{BASE}/preview.pyz" login\nTerminal=false\n'
    ):
        old.unlink()
    if changed:
        systemctl("daemon-reload")
    if not CURRENT.exists():
        sha = (PACKAGE / "SOURCE_COMMIT").read_text().strip()
        if not re.fullmatch("[0-9a-f]{40}", sha):
            raise ValueError("Invalid packaged preview commit")
        release = BASE / f"build-{sha}"
        if not release.exists():
            with tempfile.TemporaryDirectory(dir=BASE) as tmp:
                app = Path(tmp) / "app"
                assemble(PACKAGE, app)
                app.rename(release)
        switch(release)
    systemctl("enable", "--now", TIMER)
    start_session()
# END: PreviewDesktopSession
#--------#


#--------#
# BEGIN: PublishedPreview
def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def metadata(path):
    result = subprocess.run(
        ["curl", "-q", "-fsS", "--max-time", "20", f"{API}/{path}"],
        check=True, stdout=subprocess.PIPE,
    )
    return json.loads(result.stdout)


def latest():
    run = metadata("actions/workflows/ci.yml/runs?branch=kihon&event=push&per_page=1")["workflow_runs"][0]
    if (run["head_repository"]["full_name"] != REPO or run["head_branch"] != "kihon"
            or run["event"] != "push" or not re.fullmatch("[0-9a-f]{40}", run["head_sha"])):
        raise ValueError("Unexpected workflow origin")
    return run


def artifact(assets, name, directory):
    item, = [a for a in assets if a["name"] == name and not a["expired"]]
    path = directory / (name + ".zip")
    if not 0 < item["size_in_bytes"] <= 300_000_000:
        raise ValueError("Unexpected preview size")
    # The public download redirect is untrusted. Only GitHub supplies the expected digest.
    subprocess.run([
        "curl", "-q", "-fsSL", "--proto", "=https", "--max-time", "9000",
        "--connect-timeout", "20", "--max-filesize", str(item["size_in_bytes"]),
        "-o", path, f"https://nightly.link/{REPO}/actions/artifacts/{int(item['id'])}.zip",
    ], check=True)
    if "sha256:" + digest(path) != item["digest"]:
        raise ValueError("GitHub artifact digest mismatch")
    return zipfile.ZipFile(path)


def extract(archive, target):
    with tarfile.open(archive, "r:gz") as package:
        for member in package:
            if not (member.isfile() or member.isdir()) or member.mode & 0o6000:
                raise ValueError("Unexpected preview file type or mode")
            package.extract(member, target, filter="data")


def assemble(directory, target, runtime=None):
    runtime = runtime or directory / "runtime.tar.gz"
    expected = (directory / "RUNTIME_SHA256").read_text().strip()
    if digest(runtime) != expected:
        raise ValueError("Preview runtime mismatch")
    extract(runtime, target)
    extract(directory / "desktop.tar.gz", target)
    app = target / "resources/app"
    if not (os.access(target / "betterlinuxcnc-desktop", os.X_OK)
            and (app / "dist/index.html").is_file()
            and (app / "dist-electron/electron/main.js").is_file()
            and (app / "node_modules/node-pty/build/Release/pty.node").is_file()
            and not (target / "resources/app.asar").exists()):
        raise ValueError("Incomplete preview package")


def switch(release):
    link = BASE / "next"
    if link.is_symlink():
        link.unlink()
    link.symlink_to(release.name)
    link.replace(CURRENT)


def activate(release):
    previous = CURRENT.resolve() if CURRENT.exists() else None
    switch(release)
    if os.getenv("DISPLAY"):
        try:
            systemctl("restart", APP)
            time.sleep(4)
            systemctl("is-active", "--quiet", APP)
        except subprocess.CalledProcessError:
            if previous:
                switch(previous)
                systemctl("restart", APP)
            else:
                CURRENT.unlink()
            raise
    for old in BASE.glob("build-*"):
        if old not in (release, previous) and re.fullmatch(r"build-[0-9a-f]{40}", old.name):
            shutil.rmtree(old)
    print("Installed offline preview", release.name)


def update():
    run = latest()
    sha = run["head_sha"]
    release = BASE / f"build-{sha}"
    if CURRENT.resolve() == release or run["conclusion"] != "success":
        return
    assets = metadata(f"actions/runs/{run['id']}/artifacts?per_page=100")["artifacts"]
    with tempfile.TemporaryDirectory(dir=BASE) as tmp:
        directory = Path(tmp)
        with artifact(assets, f"kihon-preview-{sha}", directory) as package:
            if package.read("SOURCE_COMMIT").decode().strip() != sha:
                raise ValueError("Preview commit mismatch")
            package.extract("RUNTIME_SHA256", directory)
            package.extract("desktop.tar.gz", directory)
        runtime = BASE / "runtime.tar.gz"
        expected = (directory / "RUNTIME_SHA256").read_text().strip()
        if not runtime.exists() and (PACKAGE / "runtime.tar.gz").is_file():
            runtime = PACKAGE / "runtime.tar.gz"
        if not runtime.exists() or digest(runtime) != expected:
            runtime = BASE / "runtime.tar.gz"
            with artifact(assets, f"kihon-runtime-{sha}", directory) as package:
                package.extract("runtime.tar.gz", directory)
            if digest(directory / "runtime.tar.gz") != expected:
                raise ValueError("Runtime digest mismatch")
            (directory / "runtime.tar.gz").replace(runtime)
        assemble(directory, directory / "app", runtime)
        if metadata("branches/kihon")["commit"]["sha"] != sha:
            return
        if not release.exists():
            (directory / "app").rename(release)
        activate(release)
# END: PublishedPreview
#--------#


if __name__ == "__main__":
    if sys.argv[1] == "verify" and os.getenv("GITHUB_ACTIONS") == "true":
        with tempfile.TemporaryDirectory() as work:
            assemble(Path(sys.argv[2]), Path(work))
            subprocess.run([
                "xvfb-run", "-a", str(Path(work) / "betterlinuxcnc-desktop"),
                "--no-sandbox", "--desktop-preview", "--smoke-test",
            ], check=True, timeout=45)
    else:
        if os.getuid() == 0 or os.getuid() != os.geteuid() or pwd.getpwuid(os.getuid()).pw_name != "linuxCNC":
            if sys.argv[1] == "login":
                raise SystemExit(0)
            raise SystemExit("The linuxCNC desktop user is required")
        BASE.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (BASE / "update.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            {"install": install, "login": install, "update": update}[sys.argv[1]]()
