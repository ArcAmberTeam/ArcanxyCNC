"""Exercise an actual DEB in the disposable GitHub CI container, never a machine."""

import configparser
import datetime
import fcntl
import grp
import hashlib
import json
import os
import pty
import pwd
import re
import secrets
import select
import socket
import threading
import stat
import subprocess
import sys
import tempfile
import termios
import time
import tomllib
from pathlib import Path


def run(*arguments, **kwargs):
    try:
        return subprocess.run(arguments, check=True, text=True, capture_output=True, **kwargs)
    except subprocess.CalledProcessError as error:
        lines = ((error.stdout or "") + "\n" + (error.stderr or "")).splitlines()
        print(f"{arguments[0]} failed with exit {error.returncode}; final diagnostics:", file=sys.stderr)
        print("\n".join(lines[-50:])[-8000:], file=sys.stderr)
        raise


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def validate_deb_paths(package, source, validator=None):
    """Apply the root broker's exact archive contract before APT or postinst."""
    validator = validator or source / "app/platform/updater/src/updater/package_members.py"
    for kind, option in (("data", "--fsys-tarfile"), ("control", "--ctrl-tarfile")):
        with tempfile.TemporaryFile() as errors:
            process = subprocess.Popen(
                ["/usr/bin/dpkg-deb", option, str(package)],
                stdout=subprocess.PIPE, stderr=errors,
            )
            try:
                result = subprocess.run(
                    ["/usr/bin/python3", "-I", "-S", str(validator), kind],
                    stdin=process.stdout, capture_output=True, text=True, timeout=60,
                )
                process.stdout.close()
                require(
                    result.returncode == 0,
                    f"DEB {kind} archive rejected by root broker: {result.stderr[-8000:].strip()}",
                )
                require(process.wait(timeout=30) == 0, "dpkg-deb could not read the package archive")
            except BaseException:
                if process.poll() is None:
                    process.kill()
                process.wait()
                raise
            finally:
                process.stdout.close()


def ownership(path, user, group, mode, directory=True):
    value = Path(path).lstat()
    require((stat.S_ISDIR if directory else stat.S_ISREG)(value.st_mode), f"Unexpected file type: {path}")
    require(value.st_uid == pwd.getpwnam(user).pw_uid, f"Unexpected owner: {path}")
    require(value.st_gid == grp.getgrnam(group).gr_gid, f"Unexpected group: {path}")
    require(stat.S_IMODE(value.st_mode) == mode, f"Unexpected permissions: {path}")


def accounts_and_paths():
    operator = pwd.getpwnam("linuxcnc")
    maintenance = pwd.getpwnam("cnc-maint")
    admin = pwd.getpwnam("cnc_admin")
    require(admin.pw_uid >= 1000 and os.getgrouplist("cnc_admin", admin.pw_gid) == [admin.pw_gid], "Unexpected administrator groups")
    ownership("/var/lib/betterlinuxcnc/admin", "cnc_admin", "cnc_admin", 0o700)
    require(operator.pw_uid >= 1000 and maintenance.pw_uid >= 1000, "Invalid account UID")
    require(operator.pw_dir == "/var/lib/betterlinuxcnc/home", "Invalid operator HOME")
    require(maintenance.pw_dir == "/var/lib/betterlinuxcnc/maintenance", "Invalid maintenance HOME")
    for account in (operator, maintenance):
        names = {grp.getgrgid(gid).gr_name for gid in os.getgrouplist(account.pw_name, account.pw_gid)}
        require(not names & {"sudo", "adm", "disk", "root"}, "Privileged account group")
        require("cnc-logs" in names, "Missing read-only log group")
    for path in ("/etc/betterlinuxcnc", "/var/lib/betterlinuxcnc", "/var/cache/betterlinuxcnc", "/var/log/betterlinuxcnc"):
        ownership(path, "root", "root", 0o755)
    for child in ("home", "programs", "inbox", "machine"):
        ownership(f"/var/lib/betterlinuxcnc/{child}", "linuxcnc", "linuxcnc", 0o700)
    ownership("/var/cache/betterlinuxcnc/user", "linuxcnc", "linuxcnc", 0o700)
    ownership("/var/cache/betterlinuxcnc/update", "root", "root", 0o700)
    ownership("/var/lib/betterlinuxcnc/update", "root", "root", 0o755)
    ownership("/var/lib/betterlinuxcnc/maintenance", "root", "cnc-maint", 0o750)
    ownership("/var/log/betterlinuxcnc/launcher", "linuxcnc", "cnc-logs", 0o2750)
    return operator.pw_uid, maintenance.pw_uid


def password_digest():
    # Compare without exposing either a credential or its digest in CI output.
    value = next(line for line in Path("/etc/shadow").read_bytes().splitlines() if line.startswith(b"cnc-maint:"))
    return hashlib.sha256(value).digest()


def verify_maintenance_account():
    """Exercise installed Rust with actual account tools and authenticated sockets."""
    helper = "/usr/lib/betterlinuxcnc/account-management/cnc-maint/cnc-maint-account"
    ledger = Path("/var/lib/betterlinuxcnc/cnc-maint-policy-v1")
    ownership(helper, "root", "root", 0o755, directory=False)
    require(json.loads(run(helper, "status").stdout)["enabled"] is False, "New maintenance account is enabled")
    # Reproduce a pre-migration installation with a real existing password.
    run("/usr/sbin/betterlinuxcnc-appliance", "set-maintenance-password", input=secrets.token_urlsafe(32))
    ledger.unlink()
    run(helper, "provision")
    fields = next(line.split(":") for line in Path("/etc/shadow").read_text().splitlines() if line.startswith("cnc-maint:"))
    require(fields[1] == "!" and fields[7] == "1", "Migration retained an unlockable old password")
    listener = socket.socket(socket.AF_UNIX)
    endpoint = Path("/run/betterlinuxcnc-cnc-maint.sock")
    listener.bind(str(endpoint))
    listener.listen(1)
    listener.settimeout(15)
    operator = pwd.getpwnam("linuxcnc")
    os.chown(endpoint, operator.pw_uid, operator.pw_gid)
    endpoint.chmod(0o600)
    def request(operation, password="", success=True):
        failures = []
        def serve():
            try:
                connection, _ = listener.accept()
                with connection:
                    result = subprocess.run([helper, "serve"], stdin=connection,
                                            capture_output=True, timeout=15)
                    require(result.returncode == 0, "Account server failed")
            except BaseException as error:
                failures.append(error)
        worker = threading.Thread(target=serve)
        worker.start()
        result = subprocess.run(["/usr/sbin/runuser", "-u", "linuxcnc", "--", helper, "request", operation],
                                input=password, capture_output=True, text=True, timeout=20)
        worker.join(20)
        require(not worker.is_alive() and not failures, "Account socket exchange failed")
        require((result.returncode == 0) == success, "Unexpected account client outcome")
        require(not password or password not in result.stdout + result.stderr, "Credential leaked in output")
        return json.loads(result.stdout) if success else None
    try:
        require(request("status")["enabled"] is False, "Disabled account status lost")
        request("enable", secrets.token_urlsafe(32), success=False)
        run(helper, "enable", input=secrets.token_urlsafe(32))
        require(request("status")["enabled"] is True, "Installer could not provision maintenance credentials")
        before = password_digest()
        request("enable", secrets.token_urlsafe(32), success=False)
        request("disable", secrets.token_urlsafe(32), success=False)
        require(password_digest() == before, "Operator replaced the bootstrap credential")
        run(helper, "enable", input=secrets.token_urlsafe(32))
        require(password_digest() != before, "Password did not change")
        before = password_digest()
        run(helper, "provision")
        require(password_digest() == before, "Repeat provisioning revoked the new password")
        run(helper, "disable")
        require(request("status")["enabled"] is False, "Installer could not revoke maintenance access")
        fields = next(line.split(":") for line in Path("/etc/shadow").read_text().splitlines() if line.startswith("cnc-maint:"))
        require(fields[1] == "!" and fields[7] == "1", "Disable kept credentials or account validity")
        for account in ("cnc-maint", "nobody"):
            result = subprocess.run(["/usr/sbin/runuser", "-u", account, "--", helper, "request", "status"],
                                    capture_output=True, timeout=10)
            require(result.returncode != 0, "Unauthorized account reached account management")
    finally:
        listener.close()
        endpoint.unlink(missing_ok=True)


def verify_sleep_policy():
    config = configparser.ConfigParser(interpolation=None, strict=False)
    config.read_string(run("systemd-analyze", "cat-config", "systemd/sleep.conf").stdout)
    for key in ("AllowSuspend", "AllowHibernation", "AllowHybridSleep", "AllowSuspendThenHibernate"):
        require(not config.getboolean("Sleep", key, fallback=True), f"System sleep mode is enabled: {key}")


def verify_xsession_entry():
    """Let Debian's real argument parser resolve the installed LightDM entry."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        early = root / "early"
        early.mkdir()
        run("/usr/lib/systemd/system-generators/betterlinuxcnc-display-generator",
            str(root), str(early), str(root))
        require((early / "display-manager.service").resolve(strict=True) ==
                Path("/usr/lib/systemd/system/lightdm.service").resolve(strict=True),
                "Graphical boot did not select LightDM")
    config_dump = run("/usr/sbin/lightdm", "--show-config")
    settings = config_dump.stdout + config_dump.stderr
    for option in ("autologin-user=linuxcnc", "autologin-session=betterlinuxcnc-kiosk"):
        require(option in settings, f"Missing effective LightDM option: {option}")
    session = configparser.ConfigParser(interpolation=None)
    session.read("/usr/share/xsessions/betterlinuxcnc-kiosk.desktop")
    command = session["Desktop Entry"]["Exec"]
    # Source only the distribution's argument parser, never Xsession itself.
    # Neither Xorg, a desktop nor the CNC launcher is started in the CI container.
    script = r'''
message() { printf '%s\n' "$*" >&2; exit 41; }
errormsg() { message "$@"; }
has_option() { return 1; }
STARTUP=
. /etc/X11/Xsession.d/20x11-common_process-args
test "$STARTUP" = "$1"
printf '%s\n' "$STARTUP"
'''
    result = run("/bin/sh", "-eu", "-c", script, "xsession-entry", command)
    require(
        result.stdout.strip() == "/usr/bin/betterlinuxcnc-launch --kiosk-session "
        "--config /etc/betterlinuxcnc/launcher.json",
        "Debian Xsession did not select the dedicated installed launcher",
    )


def verify_snapshot(path, version, expected_files, expected_directories):
    snapshots = Path("/var/lib/betterlinuxcnc/recovery/snapshots")
    require(path.parent == snapshots, "Backup returned a non-fixed destination")
    ownership(path, "root", "root", 0o700)
    manifest = json.loads((path / "manifest.json").read_text())
    require(
        set(manifest) == {
            "format", "package", "sourceVersion", "createdUtc", "files", "directories"
        },
        "Unexpected snapshot manifest schema",
    )
    require(manifest["format"] == "betterlinuxcnc-snapshot-v1", "Snapshot format mismatch")
    require(manifest["package"] == "betterlinuxcnc", "Snapshot package mismatch")
    require(manifest["sourceVersion"] == version, "Snapshot installed version mismatch")
    stamp = manifest["createdUtc"]
    datetime.datetime.strptime(stamp, "%Y%m%dT%H%M%S%fZ")
    require(path.name == f"{stamp}-{version}", "Snapshot identity mismatch")
    files = {item["path"]: item for item in manifest["files"]}
    require(len(files) == len(manifest["files"]), "Duplicate snapshot source file")
    require(set(files) == set(expected_files), "Snapshot omitted or added source files")
    for source, item in files.items():
        require(
            set(item) == {"path", "mode", "uid", "gid", "size", "sha256"},
            "Unexpected snapshot file metadata",
        )
        content, metadata = expected_files[source]
        copied = path / "files" / source.lstrip("/")
        require(copied.read_bytes() == content, "Snapshot content mismatch")
        require(item["size"] == len(content), "Snapshot size mismatch")
        require(item["sha256"] == hashlib.sha256(content).hexdigest(), "Snapshot hash mismatch")
        require(
            (item["mode"], item["uid"], item["gid"]) == metadata,
            "Snapshot source ownership metadata mismatch",
        )
    directories = {item["path"]: item for item in manifest["directories"]}
    require(len(directories) == len(manifest["directories"]), "Duplicate source directory")
    require(set(directories) == expected_directories, "Snapshot source directories mismatch")
    for source, item in directories.items():
        require(set(item) == {"path", "mode", "uid", "gid"}, "Invalid directory metadata")
        require((path / "files" / source.lstrip("/")).is_dir(), "Missing snapshot directory")
        info = Path(source).stat()
        require(
            (item["mode"], item["uid"], item["gid"])
            == (stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid),
            "Snapshot source directory metadata mismatch",
        )
    copied_files = set()
    for entry in path.rglob("*"):
        info = entry.lstat()
        require(info.st_uid == 0 and info.st_gid == 0, "Snapshot entry is not root-owned")
        if stat.S_ISDIR(info.st_mode):
            require(stat.S_IMODE(info.st_mode) == 0o700, "Snapshot directory is not private")
        else:
            require(stat.S_ISREG(info.st_mode), "Snapshot contains a link or special file")
            require(stat.S_IMODE(info.st_mode) == 0o600, "Snapshot file is not private")
            copied_files.add(entry.relative_to(path).as_posix())
    require(
        copied_files == {"manifest.json"} | {"files" + name for name in expected_files},
        "Snapshot contains unexpected files",
    )


def verify_installed_backup(version, policies):
    snapshots = Path("/var/lib/betterlinuxcnc/recovery/snapshots")
    previous = [path for path in snapshots.iterdir() if path.is_dir()]
    require(len(previous) == 1, "Expected the backup made before the package rename")
    historical = previous[0]
    original = (historical / "manifest.json").read_bytes()
    metadata = json.loads(original)
    require((metadata["package"], metadata["sourceVersion"]) == ("betterlinuxcnc-qt", version),
            "Migration lost the original snapshot identity")
    sources = [Path("/etc/betterlinuxcnc"), Path("/var/lib/betterlinuxcnc/machine")]
    expected_directories = {str(source) for source in sources}
    expected_directories.update(
        str(entry) for source in sources for entry in source.rglob("*") if entry.is_dir()
    )
    source_files = [entry for source in sources for entry in source.rglob("*") if entry.is_file()]
    source_files.extend(Path(name) for name in policies if Path(name).is_file())
    expected = {}
    for path in source_files:
        info = path.stat()
        expected[str(path)] = (
            path.read_bytes(), (stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid)
        )
    password = password_digest()
    created = [historical]
    legacy = {}
    for attempt in range(4):
        result = json.loads(run("/usr/sbin/betterlinuxcnc-appliance", "backup", timeout=30).stdout)
        require(set(result) == {"snapshot", "sourceVersion", "files"}, "Invalid backup result")
        require(result["sourceVersion"] == version, "Backup result version mismatch")
        require(result["files"] == len(expected), "Backup result file count mismatch")
        current = Path(result["snapshot"])
        require(current not in created, "Backup replaced an earlier snapshot")
        created.append(current)
        ownership(snapshots.parent, "root", "root", 0o700)
        ownership(snapshots, "root", "root", 0o700)
        verify_snapshot(current, version, expected, expected_directories)
        if attempt == 0:
            # Preserve both historical recovery data and an unrelated retention entry.
            for parent in (snapshots.parent, snapshots):
                directory = parent / "legacy-before-demo"
                directory.mkdir(mode=0o700)
                marker = directory / "retain.txt"
                marker.write_bytes(b"Unrelated legacy backup must remain unchanged.\n")
                marker.chmod(0o600)
                legacy[marker] = marker.read_bytes()
        present = {
            path for path in snapshots.iterdir()
            if path.name not in {".lock", "legacy-before-demo"}
        }
        require(present == set(created[-3:]), "Backup retention did not keep exactly the latest three")
        if historical in present:
            require((historical / "manifest.json").read_bytes() == original, "Migration rewrote the original snapshot")
        for path in present - {historical}:
            verify_snapshot(path, version, expected, expected_directories)
        for marker, content in legacy.items():
            require(marker.read_bytes() == content, "Backup retention changed legacy data")
    require(not created[0].exists(), "Fourth backup did not rotate the oldest snapshot")
    for source, (content, _) in expected.items():
        require(Path(source).read_bytes() == content, "Backup changed a source file")
    require(password_digest() == password, "Backup changed maintenance credentials")
    for account in ("linuxcnc", "cnc-maint"):
        result = subprocess.run(
            ["/usr/sbin/runuser", "-u", account, "--", "/usr/bin/test", "-r",
             str(created[-1] / "manifest.json")],
            capture_output=True, text=True,
        )
        require(result.returncode == 1, "Non-root account can read a configuration snapshot")


def verify_installed_homing(source, version):
    module = Path("/usr/lib/linuxcnc/modules/zhulong_homing.so")
    content = module.read_bytes()
    require(
        content[:6] == b"\x7fELF\x02\x01" and int.from_bytes(content[18:20], "little") == 62,
        "Expected a real ELF64 amd64 homing module",
    )
    info = module.lstat()
    require(
        stat.S_ISREG(info.st_mode) and info.st_uid == info.st_gid == 0
        and not info.st_mode & 0o6022,
        "Unsafe installed homing module ownership or mode",
    )
    metadata = json.loads(Path("/usr/share/betterlinuxcnc/homing/provenance.json").read_text())
    require(metadata["schema_version"] == 1, "Invalid homing provenance schema")
    require(metadata["application_version"] == version, "Homing application version mismatch")
    require(metadata["sha256"] == hashlib.sha256(content).hexdigest(), "Homing binary digest mismatch")
    require(metadata["architecture"] == "amd64", "Homing architecture mismatch")
    require(metadata["linuxcnc"]["version"] == (source / "VERSION").read_text().strip(), "Native core version mismatch")
    require(metadata["linuxcnc"]["source_commit"] == os.environ["BUILD_SHA"], "Homing build revision mismatch")
    for name in ("homing.h", "motion.h", "emcmotcfg.h", "simple_tp.h"):
        expected = hashlib.sha256((source / "src/emc/motion" / name).read_bytes()).hexdigest()
        require(metadata["linuxcnc"]["headers"][name] == expected, "Homing used unrelated native headers")
    require(metadata["vendor"] == json.loads((source / "vendor/cnc-mesa/SOURCE.json").read_text()), "Vendor provenance changed")
    api = set(re.findall(r"EXPORT_SYMBOL\((\w+)\);", (source / "vendor/cnc-mesa/homing/src/homing.c").read_text()))
    require(len(api) == 20 and set(metadata["public_api"]) == api, "HOMEMOD public API contract changed")
    symbols = {line.split()[-1] for line in run("nm", "-D", "--defined-only", str(module)).stdout.splitlines() if line.split()}
    require(api <= symbols, "Installed homing module omitted public API symbols")
    require(metadata["validation"] == {"public_api_scenarios": 81, "hardware_verified": False}, "Unexpected homing validation claim")
    require(metadata["commissioning_profile"] == "zhulong-xyz-v5-20261026", "Missing commissioned direction profile")
    require(metadata["profile_adapter_sha256"] == hashlib.sha256((source / "tools/mesa-homing/commissioned_profile.py").read_bytes()).hexdigest(), "Profile adapter provenance mismatch")
    # The distribution core is installed for package lifecycle checks only.
    # Never dlopen this module or infer ABI compatibility from successful installation.
    print("PASS installed HOMEMOD ELF, 20 public exports and fixed source/header provenance")


def verify_pa_editor(helper):
    """Run installed nano through both public terminals and a disposable service socket."""
    address = "/run/betterlinuxcnc-startup-config.sock"
    operator = pwd.getpwnam("linuxcnc")
    maintenance = pwd.getpwnam("cnc-maint")
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(address)
        os.chown(address, operator.pw_uid, maintenance.pw_gid)
        os.chmod(address, 0o660)
        server.listen(4)
        try:
            for user, command in (
                (operator, ["/usr/bin/pa", "manage", "X.json"]),
                (maintenance, ["/usr/bin/python3", "-I", "/usr/lib/betterlinuxcnc/appliance/maintenance.py"]),
                (pwd.getpwnam("cnc_admin"), ["/usr/bin/pa", "manage", "X.json"]),
                (pwd.getpwnam("nobody"), ["/usr/bin/pa", "manage", "axes/X.json"]),
            ):
                master, slave = pty.openpty()
                termios.tcsetwinsize(slave, (23, 90))
                child = subprocess.Popen(
                    command, stdin=slave, stdout=slave, stderr=slave, cwd="/",
                    user=user.pw_uid, group=user.pw_gid, extra_groups=[],
                    env={"TERM": "xterm-256color", "LANG": "C.UTF-8", "SSH_ORIGINAL_COMMAND": "pa manage axes/X.json"},
                )
                os.close(slave)

                def expect(text):
                    output = b""
                    deadline = time.monotonic() + 15
                    while text.encode() not in output:
                        ready, _, _ = select.select([server, master], [], [], 0.25)
                        if server in ready:
                            connection, _ = server.accept()
                            with connection:
                                subprocess.run([helper, "serve"], stdin=connection, stdout=connection, check=True, timeout=15)
                        if master in ready:
                            try:
                                output += os.read(master, 65536)
                            except OSError as error:
                                raise RuntimeError(f"PA stopped before {text}: {output[-1500:]!r}") from error
                        require(time.monotonic() < deadline, f"PA timeout waiting for {text}: {output[-1500:]!r}")
                    return output

                try:
                    first = expect("^S" if user in (maintenance, operator) else "sudo pa manage")
                    require(b"X.json" in first and b"maxFeed" in first, f"Nano did not open axis JSON: {first[-1600:]!r}")
                    os.write(master, b"\x14feed")
                    expect("mm/min")
                    os.write(master, b"\x14")
                    expect("^D")
                    if user not in (maintenance, operator):
                        os.write(master, b" \x04")
                        require(child.wait(timeout=6) == 0, "Could not discard an unprivileged edit")
                        continue
                    os.write(master, b"z\x13")
                    expect("Error")
                    os.write(master, b"\x1a \x13")
                    expect("Saved")
                    os.write(master, b"x\x04")
                    require(child.wait(timeout=6) == 0, "Ctrl+D did not discard unsaved changes")
                finally:
                    os.close(master)
                    if child.poll() is None:
                        child.terminate()
                        child.wait(timeout=5)
        finally:
            os.unlink(address)
    print("PASS installed PA local and SSH editor, completion, rejected writes, undo, save and discard")


def verify_startup_configuration():
    """Use real peer credentials on a disposable Unix socket, without starting a service."""
    helper = "/usr/lib/betterlinuxcnc/manage-ini/betterlinuxcnc-startup-config"
    root = Path("/etc/betterlinuxcnc/startup-configuration")
    launcher = root.parent / "launcher.json"
    saved = launcher.read_bytes()
    require(json.loads(saved) == {"ciFixture": True}, "Unexpected machine fixture")
    client = """
import socket, sys
with socket.socket(socket.AF_UNIX) as connection:
    connection.settimeout(20)
    connection.connect(sys.argv[1])
    connection.sendall(sys.argv[2].encode())
    connection.shutdown(socket.SHUT_WR)
    print(connection.makefile().read())
"""

    def request(payload):
        with tempfile.TemporaryDirectory(dir="/run") as tmp, socket.socket(socket.AF_UNIX) as server:
            address = str(Path(tmp) / "request.sock")
            os.chmod(tmp, 0o711)
            server.bind(address)
            os.chown(address, pwd.getpwnam("linuxcnc").pw_uid, -1)
            os.chmod(address, 0o600)
            server.listen(1)
            server.settimeout(10)
            with subprocess.Popen(
                ["runuser", "-u", "linuxcnc", "--", "python3", "-c", client, address, json.dumps(payload)],
                stdout=subprocess.PIPE, text=True,
            ) as peer:
                connection, _ = server.accept()
                with connection:
                    subprocess.run([helper, "serve"], stdin=connection, stdout=connection, check=True, timeout=20)
                output, _ = peer.communicate(timeout=20)
                require(peer.returncode == 0, "Operator client failed")
                return json.loads(output)

    launcher.unlink()
    try:
        entry = root / "launcher.json"
        estop = root / "estop.json"
        original = json.loads(entry.read_text())
        require(original.get("estop") == estop.name, "Missing stop policy reference")
        require(not json.loads(estop.read_text())["external_enabled"], "Unexpected external input")
        # Emulate the previous offline layout and verify that migration is additive.
        previous = {path: path.read_bytes() for path in root.rglob("*")
                    if path.is_file() and path not in (entry, estop)}
        estop.unlink()
        require(subprocess.run([helper, "init"], capture_output=True).returncode != 0,
                "A referenced stop policy was silently replaced")
        original.pop("estop")
        entry.write_text(json.dumps(original))
        run(helper, "init")
        require(json.loads(entry.read_text())["estop"] == estop.name and estop.is_file(),
                "Legacy settings did not gain the stop policy")
        require(all(path.read_bytes() == data for path, data in previous.items()),
                "Legacy settings or derived files changed during migration")
        initial = request({"operation": "read", "count": 5})
        require(initial["values"]["axes"] == "XYZBC", "Five-axis JSON defaults unavailable")
        for index, axis in enumerate("XYZBC"):
            require(initial["values"][f"{axis}.drive"] == str(index), "Incorrect five-axis drive")
        edit = {"operation": "save", "count": 5, "revision": initial["revision"], "changes": {
            "Z.drive": "0",
            "X.maxFeed": "120", "X.scale": "320", "X.direction": "negative", "X.drive": "2",
            "mesa.model": "7i92", "mesa.address": "192.0.2.7", "mesa.stepgens": "5",
        }}
        result = request(edit)
        require("error" not in result, f"Setup write failed: {result}")
        require("error" in request(edit), "Stale profile revision accepted")
        run(helper, "init")
        require(request({"operation": "read", "count": 5}) == result, "Reprovision reset local edits")
        require(json.loads((root / "axes/X.json").read_text())["5"]["maxFeed"] == "120", "Axis save lost")
        require(json.loads((root / "motors.json").read_text())["5"]["X"]["drive"] == "2", "Drive save lost")
        require(json.loads((root / "mesa.json").read_text())["address"] == "192.0.2.7", "Mesa save lost")
        require("MAX_VELOCITY = 2\n" in (root / "generated/axis-5.ini").read_text(), "INI not regenerated")
        require("stepgen.02.position-scale -320" in (root / "generated/axis-5.hal").read_text(), "HAL not regenerated")
        for target in ("launcher.json", "mesa.json", "motors.json", "estop.json", "X.json", "Y.json", "Z.json", "B.json", "C.json"):
            doc = request({"operation": "read_json", "target": target})
            require(json.loads(doc["content"]) == json.loads((root / doc["label"]).read_text()), "PA read mismatch")
        require("error" in request({"operation": "read_json", "target": "../mesa.json"}), "Arbitrary path accepted")
        doc = request({"operation": "read_json", "target": "axes/X.json"})
        values = json.loads(doc["content"])
        save = {"operation": "save_json", "target": "axes/X.json", "revision": doc["revision"], "content": "{}"}
        require("error" in request(save), "Incomplete JSON accepted")
        values["5"]["maxFeed"] = "240"
        save["content"] = json.dumps(values)
        require(request(save)["revision"] != doc["revision"], "PA save did not change revision")
        require("error" in request(save), "PA accepted a stale revision")
        require("stepgen.02.maxvel 4\n" in (root / "generated/axis-5.hal").read_text(), "PA did not regenerate HAL")
        stop_doc = request({"operation": "read_json", "target": "estop.json"})
        policy = json.loads(stop_doc["content"])
        policy["external_enabled"] = True
        policy["mesa"] = {"gpio": 32, "closed_level": "low"}
        stop_edit = {"operation": "save_json", "target": "estop.json",
                     "revision": stop_doc["revision"], "content": json.dumps(policy)}
        updated = request(stop_edit)
        require("error" not in updated, "Stop settings did not save")
        generated = root / "generated/axis-5.hal"
        require("gpio.032.in_not => estop-latch.0.fault-in" in generated.read_text(),
                "Missing active-low stop input")
        stop_edit.update(revision=updated["revision"], content=stop_doc["content"])
        require("error" not in request(stop_edit), "Software stop did not save")
        require("gpio.032" not in generated.read_text() and "net software-estop " in generated.read_text(),
                "Disabled external input still participates in the stop circuit")
        verify_pa_editor(helper)
        require(json.loads((root / "axes/X.json").read_text()) == values, "Editor discard lost saved values")
        require(not launcher.exists(), "Setup activated a machine")
        # Exercise the installed writer and read-only preflight without loading a driver.
        doc = request({"operation": "read_json", "target": "launcher.json"})
        profile = json.loads(doc["content"])
        runtime = root / "generated/runtime.json"
        def activate(mode, revision):
            profile["mode"] = mode
            return request({"operation": "save_json", "target": "launcher.json",
                            "revision": revision, "content": json.dumps(profile)})

        require("error" in activate("jog", doc["revision"]), "Incomplete settings accepted")
        require(not runtime.exists(), "Rejected activation left a runtime behind")
        result = request({"operation": "save", "count": 5, "revision": doc["revision"],
                          "changes": {axis + ".scale": "320" for axis in "YZBC"}})
        profile["verification"].update(safety_chain=True, switch_inputs=True, drive_wiring_and_scale=True)
        result = activate("jog", result["revision"])
        require("error" not in result, f"Jog configuration failed: {result}")
        require(json.loads(runtime.read_text()) == {"ini": "axis-5.ini"}, "Unexpected runtime entry")
        require("motion.homing-inhibit true" in generated.read_text(), "Jog session allows homing")
        require("error" in activate("ready", result["revision"]), "Unreviewed homing accepted")
        profile["verification"].update(motor_mapping=True, motor_directions=True, homing_speeds=True)
        result = activate("ready", result["revision"])
        require("error" not in result, f"Reviewed configuration failed: {result}")
        require(json.loads(run("runuser", "-u", "linuxcnc", "--", helper, "status").stdout)["runtime"]
                == "ready", "Operator preflight rejected the generated runtime")
        require("motion.homing-inhibit false" in generated.read_text(), "Reviewed homing still inhibited")
        require("joint.0.motor-pos-cmd => hm2_7i92.0.stepgen.02.position-cmd" in generated.read_text(),
                "Command path lost remapped X channel")
        require("error" in request({"operation": "save", "count": 5, "revision": result["revision"],
                                    "changes": {"Y.scale": "150"}}), "Stale verification survived an edit")
        generated.write_text(generated.read_text() + "# drift\n")
        require(subprocess.run([helper, "status"], capture_output=True).returncode != 0,
                "The generated HAL was not verified")
        profile["verification"] = dict.fromkeys(profile["verification"], False)
        require("error" not in activate("setup", result["revision"]), "Could not return to setup")
        require(not runtime.exists() and ".position-cmd" not in generated.read_text(), "Runtime retained")
    finally:
        launcher.write_bytes(saved)


def verify_pa_configuration():
    """Exercise the installed fixed helper through the actual maintenance sudo grant."""
    helper = "/usr/lib/betterlinuxcnc/manage-ini/pa-config"
    ownership(helper, "root", "root", 0o755, directory=False)
    require(Path(helper).read_bytes().startswith(b"\x7fELF"), "Missing PA configuration ELF")
    launcher = Path("/etc/betterlinuxcnc/launcher.json")
    previous_launcher = launcher.read_bytes()
    require(json.loads(previous_launcher) == {"ciFixture": True}, "PA fixture must only replace the known CI retention fixture")
    machine = Path("/etc/betterlinuxcnc/machine")
    machine.mkdir(exist_ok=True)
    ini = machine / "pa-ci.ini"
    require(not ini.exists(), "PA fixture must not replace an existing INI")
    initial = "[EMC]\nMACHINE = CI file-only fixture\n[AXIS_X]\nMIN_LIMIT = 0\nMAX_LIMIT = 400\n"
    ini.write_text(initial)
    ini.chmod(0o644)
    launcher.write_text(json.dumps({"ini": str(ini)}))
    launcher.chmod(0o644)

    def request(value, ok=True, account="cnc-maint", extra=()):
        result = subprocess.run(
            ["/usr/sbin/runuser", "-u", account, "--", "/usr/bin/sudo", "-n", "--", helper, *extra],
            input=json.dumps(value), text=True, capture_output=True, timeout=45,
        )
        require((result.returncode == 0) == ok, f"Unexpected PA helper result: {result.stdout} {result.stderr}")
        return json.loads(result.stdout) if result.stdout else {}

    try:
        loaded = request({"operation": "read", "target": "ini"})["document"]
        require(loaded["content"] == initial, "PA did not load current INI")
        request({"operation": "read", "target": "/etc/shadow"}, ok=False)
        request({"operation": "read", "target": "ini"}, ok=False, account="linuxcnc")
        request({"operation": "read", "target": "ini"}, ok=False, extra=("--path", "/etc/shadow"))
        updated = initial + "[PA_CAM]\nDIMENSION_SOURCE = working_volume\nTABLE_X_MM = 300\nTABLE_Y_MM = 200\nTABLE_Z_MM = 80\n"
        save = {"operation": "save", "target": "ini", "revision": loaded["revision"], "content": updated}
        with Path("/var/lib/betterlinuxcnc/configuration.lock").open() as lease:
            fcntl.flock(lease, fcntl.LOCK_SH | fcntl.LOCK_NB)
            request(save, ok=False)
        lock = Path("/tmp/linuxcnc.lock")
        with lock.open("x"):
            try:
                request(save, ok=False)
            finally:
                lock.unlink()
        request({**save, "content": "[invalid"}, ok=False)
        with Path("/var/lib/betterlinuxcnc/recovery/snapshots/.lock").open() as snapshot_lock:
            fcntl.flock(snapshot_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            response = request(save, ok=False)
            require("Backup failed" in response["error"], "PA did not fail closed on backup failure")
        require(ini.read_text() == initial, "Rejected PA save changed the INI")
        saved = request(save)["document"]
        require(ini.read_text() == updated, "PA save did not reach the installed INI")
        require(saved["revision"] != loaded["revision"], "PA revision did not change")
        require(ini.stat().st_uid == 0 and stat.S_IMODE(ini.stat().st_mode) == 0o644, "PA changed INI ownership")
        request(save, ok=False)
        current_launcher = request({"operation": "read", "target": "launcher.json"})["document"]
        request({"operation": "save", "target": "launcher.json", "revision": current_launcher["revision"],
                 "content": json.dumps({"ini": str(ini), "startup_timeout": 60})})
        require(json.loads(launcher.read_text())["startup_timeout"] == 60, "Launcher save was lost")
        # Atomic migrations retain headerless installed presets through the Rust writer.
        original = machine / "axis-5.ini"
        require(not original.exists(), "Axis staging fixture must not replace an existing preset")
        preset = "[KINS]\nJOINTS = 5\nKINEMATICS = trivkins coordinates=XYZBC\n[TRAJ]\nCOORDINATES = XYZBC\n"
        original.write_text(preset)
        original.chmod(0o644)
        try:
            with tempfile.TemporaryDirectory(prefix=".axis-upgrade-", dir=launcher.parent) as stage:
                run(helper, "stage-axis", "axis-5.ini", input=preset, cwd=stage)
                require((Path(stage) / original.name).read_text() == preset, "Rust staging changed the installed preset")
                (Path(stage) / original.name).unlink()
                rejected = subprocess.run([helper, "stage-axis", "axis-5.ini"], input=preset + "; changed\n",
                                          cwd=stage, text=True, capture_output=True)
                require(rejected.returncode != 0 and not (Path(stage) / original.name).exists(), "Headerless staging accepted changed source")
            rejected = subprocess.run([helper, "seed-axis", "axis-5.ini"], input=preset, text=True, capture_output=True)
            require(rejected.returncode != 0, "Seeding accepted a headerless profile")
            require(original.read_text() == preset, "Staging changed its source")
        finally:
            original.unlink()
        ini.unlink()
        ini.symlink_to("/etc/passwd")
        request({"operation": "read", "target": "ini"}, ok=False)
    finally:
        ini.unlink(missing_ok=True)
        launcher.write_bytes(previous_launcher)


def verify_maintenance_workspace(package, source, version):
    """Build through the installed non-root CLI; inspect artifacts without running CNC."""
    helper = "/usr/lib/betterlinuxcnc/account-management/cnc-maint/cnc-maint-account"
    workspace = Path("/var/lib/betterlinuxcnc/build")
    ownership(str(workspace), "root", "root", 0o755)
    for child in ("src", "work", "packages", "home"):
        ownership(str(workspace / child), "cnc-maint", "cnc-maint", 0o700)
    result = run("runuser", "-u", "cnc-maint", "--", helper, "workspace", "build-status")
    require(str(workspace) in result.stdout, "Maintenance workspace is unavailable")
    for account in ("root", "linuxcnc", "nobody"):
        result = subprocess.run(["runuser", "-u", account, "--", helper, "workspace", "build-status"], capture_output=True)
        require(result.returncode != 0, "Workspace accepted an unauthorized OS account")
    for args in (("git", "clone", "file:///etc"), ("git", "-c", "alias.x=!id", "x"), ("install-deb", "../outside.deb")):
        result = subprocess.run(["runuser", "-u", "cnc-maint", "--", helper, "workspace", *args], capture_output=True)
        require(result.returncode != 0, "Workspace accepted an unsupported command")
    # The checkout is a CI fixture; production Git remains HTTPS-only.
    import shutil
    checkout = workspace / "src/ArcanxyCNC"
    shutil.copytree(source, checkout, symlinks=True, ignore=shutil.ignore_patterns(".git", "__pycache__", "target"))
    run("chown", "-hR", "cnc-maint:cnc-maint", str(checkout))
    # A newer source version must not silently change the installed base version.
    cmake = checkout / "CMakeLists.txt"
    cmake.write_text(cmake.read_text().replace("VERSION " + version, "VERSION 99.1.1.1", 1))
    metadata = checkout / "app/desktop/python/bettercnc/__init__.py"
    metadata.write_text(metadata.read_text().replace(version, "99.1.1.1"))
    # Model a machine that already installed a local build of this release.
    origin = Path("/var/lib/betterlinuxcnc/build-origin.json")
    origin.write_text(json.dumps({"schema_version": 1, "version": version, "sha256": "1" * 64}))
    origin.chmod(0o644)
    subprocess.run(["runuser", "-u", "cnc-maint", "--", helper, "workspace", "build-deb"], check=True, timeout=1500, umask=0o002)
    built = list((workspace / "packages").glob("*.deb"))
    require(len(built) == 1, "Local build did not produce one package")
    require(run("dpkg-deb", "-f", str(built[0]), "Version").stdout.strip() == version, "Local build changed the Debian version")
    validate_deb_paths(built[0], source)
    with tempfile.TemporaryDirectory() as temporary:
        run("dpkg-deb", "-x", str(built[0]), temporary)
        for path in ("usr/lib/linuxcnc/modules/zhulong_homing.so", "usr/share/betterlinuxcnc/homing/provenance.json"):
            require((Path(temporary) / path).read_bytes() == (Path("/") / path).read_bytes(), "Local build replaced the commissioned homing payload")
        toolchain = Path("usr/lib/betterlinuxcnc/package-build/node.tar.xz")
        require((Path(temporary) / toolchain).read_bytes() == (Path("/") / toolchain).read_bytes(),
                "Local DEB did not retain the frontend toolchain for the next rebuild")
        metadata = Path(temporary) / "usr/lib/betterlinuxcnc/python/bettercnc/__init__.py"
        require('__version__ = "' + version + '"' in metadata.read_text(), "Local desktop version differs from its DEB")
    # Exercise origin presentation with a real root-owned record, no machine operation.
    origin.write_text(json.dumps({"schema_version": 1, "version": version, "sha256": hashlib.sha256(built[0].read_bytes()).hexdigest()}))
    origin.chmod(0o644)
    try:
        state = json.loads(run("betterlinuxcnc-updater", "status", env={"PATH":"/usr/bin:/bin", "HOME":"/root"}).stdout)
        require(state["self_compiled"] is True, "Self-compiled origin is not visible")
    finally:
        origin.unlink()
    state = json.loads(run("betterlinuxcnc-updater", "status", env={"PATH":"/usr/bin:/bin", "HOME":"/root"}).stdout)
    require(state["self_compiled"] is False, "Official origin did not clear")
    # Missing machine context must refuse the explicit upload before installation.
    before = run("dpkg-query", "-W", "-f=${Version}", "betterlinuxcnc").stdout
    result = subprocess.run(["betterlinuxcnc-updater", "maintenance-install"], stdin=built[0].open("rb"), capture_output=True)
    require(result.returncode != 0, "Local installation ran without a managed controller context")
    require(run("dpkg-query", "-W", "-f=${Version}", "betterlinuxcnc").stdout == before, "Rejected installation changed package state")
    print("Installed maintenance CLI built a same-version DEB as cnc-maint; archive, retained HOMEMOD, origin and preflight refusal verified")


def verify_package_rename(package, source, version):
    bridge = package.with_name(f"betterlinuxcnc-qt_{version}_amd64.deb")
    require(run("dpkg-deb", "-f", bridge, "Package").stdout.strip() == "betterlinuxcnc-qt",
            "Existing updater cannot identify the migration package")
    with tempfile.TemporaryDirectory() as temp:
        validator = Path(temp) / "legacy_package_members.py"
        policy = (source / "app/platform/updater/src/updater/package_members.py").read_bytes()
        policy = policy.replace(b'usr/share/doc/betterlinuxcnc"', b'usr/share/doc/betterlinuxcnc-qt"')
        policy = policy.replace(b'usr/share/applications/betterlinuxcnc.desktop', b'usr/share/applications/betterlinuxcnc-qt.desktop')
        require(hashlib.sha256(policy).hexdigest() == "e1b971ce3f6982ad32ab84d1e53f8aba2c24d420180c982a7dcd8ee121a2c67d",
                "Migration fixture must match the shipped legacy archive validator")
        validator.write_bytes(policy)
        validate_deb_paths(bridge, source, validator)
    # Seed an older dpkg identity with a locally edited conffile. Its updater
    # would select only the old-name release asset checked above.
    config = Path("/etc/betterlinuxcnc/updater.json")
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        tree = directory / "old"
        control = tree / "DEBIAN"
        control.mkdir(parents=True)
        (control / "control").write_text(
            f"Package: betterlinuxcnc-qt\nVersion: {version}~previous\nArchitecture: amd64\n"
            "Maintainer: CI <ci@invalid.invalid>\nDescription: Prior application identity fixture\n"
        )
        (control / "conffiles").write_text(str(config) + "\n")
        previous = tree / config.relative_to("/")
        previous.parent.mkdir(parents=True)
        previous.write_bytes((source / "app/platform/updater/packaging/updater.json").read_bytes())
        fixture = directory / "previous.deb"
        run("dpkg-deb", "--build", tree, fixture)
        run("dpkg", "--install", fixture)
    modified = config.read_bytes() + b"\n"
    config.write_bytes(modified)
    # dpkg preserves directory modes during upgrades. Older manual installations
    # used group-writable application roots; provisioning must protect them.
    for name in ("/usr/lib/betterlinuxcnc", "/usr/share/betterlinuxcnc", "/usr/share/doc/betterlinuxcnc-qt"):
        path = Path(name)
        path.mkdir(parents=True, exist_ok=True)
        path.chmod(0o775)
    run("apt-get", "--yes", "--no-remove", "--no-install-recommends", "install", str(bridge))
    guard = "/usr/lib/betterlinuxcnc/rename-apt-guard"
    refused = subprocess.run([guard], input="VERSION 2\n\nlinuxcnc-uspace 2.9 > - **REMOVE**\n", text=True)
    require(refused.returncode != 0, "Rename allowed an unrelated removal")
    require(config.read_bytes() == modified, "Bridge upgrade overwrote the existing conffile")
    require(run("dpkg-query", "-W", "-f=${Version}", "betterlinuxcnc-qt").stdout == version,
            "The old package identity did not upgrade to the bridge release")
    run("/usr/sbin/betterlinuxcnc-appliance", "backup")
    run("apt-get", "--yes", "--no-install-recommends", "-o", f"DPkg::Pre-Install-Pkgs::={guard}",
        "-o", f"DPkg::Tools::Options::{guard}::Version=2", "-o", "Dpkg::Options::=--force-confold", "--reinstall", "install", str(package))
    require(config.read_bytes() == modified, "Package rename overwrote the existing conffile")
    require(not Path("/usr/share/betterlinuxcnc/package-rename").exists(), "Bridge marker survived migration")
    require(run("dpkg-query", "-S", "/usr/bin/betterlinuxcnc-updater").stdout.startswith("betterlinuxcnc: "),
            "The canonical package must own the installed updater")
    status = subprocess.run(["dpkg-query", "-W", "-f=${db:Status-Status}", "betterlinuxcnc-qt"],
                            capture_output=True, text=True)
    require(status.stdout != "installed", "The former package is still installed")


def verify_interrupted_mesa_check():
    # Exercise the installed public CLI without network or hardware requests.
    script = r'''
import fcntl, json, os, pathlib, subprocess
cache = pathlib.Path('/var/cache/betterlinuxcnc/user/mesa-update')
cache.mkdir(mode=0o700, exist_ok=True)
record = cache / 'status.json'
assert not record.exists(), 'Unexpected Mesa fixture state'
status = dict(schema_version=1, component='mesa-update', phase='checking',
             message='Interrupted fixture', updated_unix=1, host_boot_id=None,
             installed_app_version=None, available_version=None,
             app_latest_version=None, mesa_latest_version=None, manifest=None,
             firmware_downloaded=False, flash_enabled=False)
record.write_text(json.dumps(status))
record.chmod(0o600)
def read():
    return json.loads(subprocess.check_output(
        ['/usr/bin/betterlinuxcnc-mesa-update', 'status'], text=True, timeout=10))
try:
    with (cache / 'operation.lock').open('w') as lock:
        os.fchmod(lock.fileno(), 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert read()['phase'] == 'checking'
    observed = read()
    assert observed['phase'] == 'error'
    assert observed['updated_unix'] == 1
    assert json.loads(record.read_text()) == status
finally:
    record.unlink()
'''
    run("runuser", "-u", "linuxcnc", "--", "python3", "-I", "-c", script)


def main():
    require(os.environ.get("GITHUB_ACTIONS") == "true" and os.geteuid() == 0, "GitHub CI container required")
    package, source = map(Path, sys.argv[1:])
    version = tomllib.loads((source / "app/desktop/pyproject.toml").read_text())["project"]["version"]
    fields = {field: run("dpkg-deb", "--field", str(package), field).stdout.strip() for field in ("Package", "Version", "Architecture")}
    require(fields == {"Package": "betterlinuxcnc", "Version": version, "Architecture": "amd64"}, "Incorrect package metadata")
    require(package.name == f"betterlinuxcnc_{version}_amd64.deb", "Incorrect package filename")
    validate_deb_paths(package, source)
    with tempfile.TemporaryDirectory() as temporary:
        control = Path(temporary)
        run("dpkg-deb", "--control", str(package), str(control))
        require({item.name for item in control.iterdir()} <= {"control", "md5sums", "conffiles", "postinst"}, "Unexpected control file")
        require((control / "postinst").read_bytes() == (source / "tools/appliance/packaging/postinst").read_bytes(), "Unexpected postinst bytes")
        require(stat.S_IMODE((control / "postinst").stat().st_mode) == 0o755, "postinst must be executable")
    verify_package_rename(package, source, version)
    desktop = Path("/usr/lib/betterlinuxcnc/desktop")
    for name in ("betterlinuxcnc-desktop", "chrome_crashpad_handler"):
        ownership(str(desktop / name), "root", "root", 0o755, directory=False)
    ownership(str(desktop / "resources/app.asar"), "root", "root", 0o644, directory=False)
    require(not (desktop / "chrome-sandbox").exists(), "Unexpected setuid sandbox helper")
    for name in ("/usr/lib/betterlinuxcnc", "/usr/share/betterlinuxcnc", "/usr/share/doc/betterlinuxcnc"):
        ownership(name, "root", "root", 0o755)
    verify_xsession_entry()
    verify_sleep_policy()
    for name, directory in (
        ("betterlinuxcnc-axis-profile@.service", "/usr/lib/systemd/system"),
        ("betterlinuxcnc-startup-config.socket", "/usr/lib/systemd/system"),
        ("betterlinuxcnc-startup-config@.service", "/usr/lib/systemd/system"),
        ("00-betterlinuxcnc-axis-settings.rules", "/usr/share/polkit-1/rules.d"),
    ):
        installed = Path(directory) / name
        ownership(str(installed), "root", "root", 0o644, directory=False)
        require(installed.read_bytes() == (Path("/usr/lib/betterlinuxcnc/appliance") / name).read_bytes(), "Axis maintenance integration was not registered")
    require(
        run("dpkg-query", "-S", "/usr/bin/mesaflash").stdout.strip() == "mesaflash: /usr/bin/mesaflash",
        "The fixed mesaflash command must come from the distribution package",
    )
    require(Path("/usr/bin/mesaflash").read_bytes().startswith(b"\x7fELF"), "Missing real mesaflash dependency")
    identities = accounts_and_paths()
    verify_maintenance_account()
    require(not Path("/etc/betterlinuxcnc/launcher.json").exists(), "Package imported a machine configuration")
    setup = json.loads(run("runuser", "-u", "linuxcnc", "--", "betterlinuxcnc-launch", "--check",
                           "--config", "/etc/betterlinuxcnc/launcher.json").stdout)
    require(setup["setup"] and setup["selected_axis_count"] == 3, "Missing startup settings")
    require(setup["configured_axis_count"] is None, "Offline settings incorrectly reported as commissioned")
    for args in ([], ["--config", "/etc/betterlinuxcnc/startup-configuration/launcher.json"]):
        result = run("runuser", "-u", "linuxcnc", "--", "betterlinuxcnc-launch", "--check", *args, cwd="/")
        require(json.loads(result.stdout) == setup, "Startup configuration entry points disagree")
    require(not Path("/etc/lightdm/lightdm.conf.d/90-betterlinuxcnc.conf").exists(), "Package activated display policy")
    require("ForceCommand /usr/bin/python3 -I /usr/lib/betterlinuxcnc" not in Path("/etc/ssh/sshd_config").read_text(), "Package activated SSH policy")
    for executable in (
        "betterlinuxcnc-cam-link", "betterlinuxcnc-updater",
        "betterlinuxcnc-mesa-update", "betterlinuxcnc-mesa-flash",
    ):
        require(Path("/usr/bin", executable).read_bytes().startswith(b"\x7fELF"), "Expected a real Linux Rust binary")
        run(f"/usr/bin/{executable}", "--help")
    installed_version = run("/usr/bin/python3", "-c", "import sys; sys.path.insert(0, '/usr/lib/betterlinuxcnc/python'); from bettercnc import __version__; print(__version__)").stdout.strip()
    system_info = "/usr/lib/betterlinuxcnc/system-info/betterlinuxcnc-system-info"
    ownership(system_info, "root", "root", 0o755, directory=False)
    snapshot = json.loads(run("/usr/sbin/runuser", "-u", "linuxcnc", "--", system_info, "--json").stdout)
    require(snapshot["schemaVersion"] == 1, "System information schema mismatch")
    require(snapshot["kernel"] == Path("/proc/sys/kernel/osrelease").read_text().strip(), "System information must report the running kernel")
    require(snapshot["cpu"]["logicalCores"] > 0 and snapshot["memory"]["totalBytes"] > 0, "Missing real host information")
    require(installed_version == version, "Installed application version mismatch")
    verify_installed_homing(source, version)
    verify_interrupted_mesa_check()
    run("/usr/bin/python3", str(source / ".github/ci/check-error-records.py"), str(source))
    verify_maintenance_workspace(package, source, version)

    # PA is installed in PATH without aliases, shell profiles, or elevated mode.
    ownership("/usr/bin/pa", "root", "root", 0o755, directory=False)
    require(Path("/usr/bin/pa").read_bytes().startswith(b"\x7fELF"), "Missing real PA binary")
    for target in ("ini", "launcher.json"):
        result = run("/usr/sbin/runuser", "-u", "cnc-maint", "--", "/usr/bin/pa", "manage", target, input="help\nexit\n")
        require("interactive terminal" in result.stdout, "PA non-TTY mode must explain how to open the editor")
        result = run("/usr/sbin/runuser", "-u", "cnc-maint", "--", "/usr/bin/env", f"SSH_ORIGINAL_COMMAND=pa manage {target}", "/usr/bin/python3", "-I", "/usr/lib/betterlinuxcnc/appliance/maintenance.py", input="exit\n")
        require("PA /" in result.stdout, "SSH fixed-command routing did not reach PA")
    for account in ("root", "linuxcnc"):
        result = subprocess.run(
            ["/usr/sbin/runuser", "-u", account, "--", "/usr/bin/env", "USER=cnc-maint", "LOGNAME=cnc-maint", "/usr/bin/pa", "manage", "ini"],
            capture_output=True, text=True, timeout=10,
        )
        require(result.returncode == 77, "PA accepted an unauthorized OS account")

    # Exercise upgrade preservation with private, synthetic data, never machine commands.
    fixtures = {
        "/etc/betterlinuxcnc/launcher.json": b'{"ciFixture":true}\n',
        "/var/lib/betterlinuxcnc/programs/retain.ngc": b"; retained CI program\n",
        "/var/lib/betterlinuxcnc/inbox/retain.ngc": b"; retained CI inbox\n",
        "/var/lib/betterlinuxcnc/machine/tool.tbl": b"; retained CI tool data\n",
        "/var/log/betterlinuxcnc/launcher/retain.log": b"retained CI log\n",
    }
    for name, content in fixtures.items():
        Path(name).write_bytes(content)
    updater = Path("/etc/betterlinuxcnc/updater.json")
    fixtures[str(updater)] = updater.read_bytes() + b"\n"
    updater.write_bytes(fixtures[str(updater)])
    run("/usr/sbin/betterlinuxcnc-appliance", "set-maintenance-password", input=secrets.token_urlsafe(32) + "\n")
    password = password_digest()
    policies = json.loads(run("/usr/sbin/betterlinuxcnc-appliance", "plan").stdout)["policyFiles"]
    previous = {name: Path(name).read_bytes() if Path(name).is_file() else None for name in policies}
    run("dpkg", "--force-confold", "--install", str(package))
    verify_sleep_policy()
    require(accounts_and_paths() == identities, "Repeated install changed account identities")
    require(password_digest() == password, "Repeated install changed maintenance credentials")
    for name, content in fixtures.items():
        require(Path(name).read_bytes() == content, f"Repeated install changed persistent data: {name}")
    for name, content in previous.items():
        require((Path(name).read_bytes() if Path(name).is_file() else None) == content, f"Repeated install changed login policy: {name}")

    # Explicit activation is tested only here, in a container with no init or machine.
    run("ssh-keygen", "-A")
    Path("/run/sshd").mkdir(exist_ok=True)
    run("/usr/sbin/betterlinuxcnc-appliance", "activate")
    # Reproduce an activated pre-PA appliance, then upgrade through real postinst.
    ssh_policy = Path("/etc/ssh/sshd_config")
    sudo_policy = Path("/etc/sudoers")
    ssh_policy.write_text(ssh_policy.read_text().replace("PermitTTY yes", "PermitTTY no"))
    sudo_policy.write_text("\n".join(line for line in sudo_policy.read_text().split("\n") if "pa-config" not in line and "cnc-admin-sudo" not in line and "cnc-maint-account" not in line))
    run("dpkg", "--force-confold", "--install", str(package))
    require(password_digest() == password, "Maintenance policy migration changed credentials")
    require(list(Path("/var/lib/betterlinuxcnc/recovery").glob("*-pa-policy/policies.json")), "Missing pre-PA policy recovery")
    run("/usr/sbin/sshd", "-t")
    run("/usr/sbin/visudo", "-c")
    effective = run("/usr/sbin/sshd", "-T", "-C", "user=cnc-maint,host=localhost,addr=127.0.0.1").stdout
    for setting in ("allowusers cnc-maint", "permitrootlogin no", "permittty yes", "disableforwarding yes", "forcecommand /usr/bin/python3 -I /usr/lib/betterlinuxcnc/appliance/maintenance.py"):
        require(setting in effective.splitlines(), f"Missing effective SSH restriction: {setting}")
    sudo_rules = [
        line.strip() for line in Path("/etc/sudoers").read_text().splitlines()
        if line.strip() and not line.lstrip().startswith(("#", "Defaults"))
    ]
    require(sudo_rules == [
        "root ALL=(ALL:ALL) ALL",
        'cnc-maint ALL=(root) NOPASSWD: /usr/lib/betterlinuxcnc/manage-ini/pa-config ""',
        '@include /etc/betterlinuxcnc/cnc-admin-sudo',
    ], "Unexpected ordinary-user sudo rule or include")
    require("#include" not in Path("/etc/sudoers").read_text(), "Unexpected sudoers include")
    for account in ("linuxcnc", "cnc-maint"):
        # Listing as root can succeed while reporting that the selected user has no grants.
        # Exercise actual denial from each unprivileged identity using a read-only command.
        result = subprocess.run(
            ["/usr/sbin/runuser", "-u", account, "--", "/usr/bin/sudo", "-n", "-k",
             "/usr/bin/id", "-u"],
            capture_output=True, text=True,
        )
        require(
            result.returncode != 0 and result.stdout.strip() != "0",
            f"Unexpected sudo execution by {account}: {result.stdout} {result.stderr}",
        )
    verify_installed_backup(version, policies)
    verify_pa_configuration()
    verify_startup_configuration()
    ownership("/etc/betterlinuxcnc/cnc-admin-sudo", "root", "root", 0o440, directory=False)
    require("PASSWD: ALL" not in Path("/etc/betterlinuxcnc/cnc-admin-sudo").read_text(), "Package opened admin sudo")
    print("DEB metadata, Rust binaries, provisioning, data retention, PA configuration, SSH/sudo and private backup rotation passed")


if __name__ == "__main__":
    main()
