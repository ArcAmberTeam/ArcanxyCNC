"""Exercise the real socket-activated account service on an isolated hosted runner."""
import json
import os
from pathlib import Path
import pwd
import secrets
import shutil
import subprocess
import sys


def run(*args, **kwargs):
    result = subprocess.run(args, check=False, capture_output=True, text=True, timeout=30, **kwargs)
    if result.returncode:
        raise RuntimeError(f"{args[0]} failed: {result.stderr}")
    return result


def main():
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.geteuid() != 0:
        raise RuntimeError("Only run in the isolated GitHub hosted job")
    for name in ("linuxcnc", "cnc-maint", "cnc_admin"):
        try:
            pwd.getpwnam(name)
        except KeyError:
            pass
        else:
            raise RuntimeError("Refuse to replace an existing test account")
    run("useradd", "--user-group", "--no-create-home", "--shell", "/bin/sh", "linuxcnc")
    run("useradd", "--user-group", "--no-create-home", "--shell", "/bin/sh",
        "--home-dir", "/var/lib/betterlinuxcnc/maintenance", "cnc-maint")
    run("useradd", "--user-group", "--no-create-home", "--shell", "/bin/sh",
        "--home-dir", "/var/lib/betterlinuxcnc/admin", "cnc_admin")
    root = Path("/var/lib/betterlinuxcnc")
    root.mkdir(mode=0o755)
    Path("/etc/betterlinuxcnc").mkdir(mode=0o755)
    helper = Path("/usr/lib/betterlinuxcnc/account-management/cnc-maint/cnc-maint-account")
    helper.parent.mkdir(parents=True)
    shutil.copyfile(sys.argv[1], helper)
    helper.chmod(0o755)
    previous_sudo = Path("/etc/betterlinuxcnc/cnc-maint-sudo")
    previous_sudo.write_text("cnc-maint ALL=(ALL:ALL) NOTAFTER=20990101000000Z NOPASSWD: ALL\n")
    previous_sudo.chmod(0o440)
    run(str(helper), "provision")
    assert "NOPASSWD: ALL" not in previous_sudo.read_text()
    build_unit = Path("/usr/lib/systemd/system/betterlinuxcnc-cnc-maint-build@.service")
    expected_unit = build_unit.read_text()
    build_unit.write_text(expected_unit.replace("AmbientCapabilities=CAP_SETUID CAP_SETGID\n", ""))
    run(str(helper), "provision")
    assert build_unit.read_text() == expected_unit
    run("systemctl", "is-active", "--quiet", "betterlinuxcnc-cnc-maint.socket")
    build_socket = "/run/betterlinuxcnc-cnc-maint-build.sock"
    probe = """
import socket, sys
with socket.socket(socket.AF_UNIX) as connection:
    connection.settimeout(10)
    connection.connect(sys.argv[1])
    connection.sendall(b'local-package-fixture')
    connection.shutdown(socket.SHUT_WR)
    reply = bytearray()
    try:
        while chunk := connection.recv(4096):
            reply.extend(chunk)
    except ConnectionResetError:
        pass
    assert (b'LOCAL-INSTALL-COMPLETE' in reply) == (sys.argv[2] == 'allowed')
"""
    installer = Path("/usr/bin/betterlinuxcnc-updater")
    if installer.exists():
        raise RuntimeError("Refuse to replace an existing updater")
    installer.write_text("#!/usr/bin/python3\nimport os, sys, subprocess\nassert os.getuid() == 0\nassert sys.argv[1:] == ['maintenance-install']\nassert subprocess.check_output(['/usr/sbin/runuser', '-u', 'linuxcnc', '--', '/usr/bin/id', '-un'], text=True).strip() == 'linuxcnc'\nassert sys.stdin.buffer.read() == b'local-package-fixture'\n")
    installer.chmod(0o755)
    def upload(expected):
        run("runuser", "-u", "cnc-maint", "--", "/usr/bin/python3", "-c", probe, build_socket, expected)
    def request(operation, password=""):

        result = run("runuser", "-u", "linuxcnc", "--", str(helper), "request", operation, input=password)
        if password and password in result.stdout + result.stderr:
            raise RuntimeError("Credential leaked")
        return json.loads(result.stdout)["enabled"]
    try:
        assert request("status") is False
        upload("denied")
        password = secrets.token_urlsafe(32)
        for op, value in (("desktop-status", ""), ("enable", secrets.token_urlsafe(32)), ("disable", "")):
            denied = subprocess.run(["runuser", "-u", "linuxcnc", "--", str(helper), "request", op],
                                    input=value, capture_output=True, text=True, timeout=30)
            assert denied.returncode != 0
        run(str(helper), "enable", input=password)
        run(str(helper), "provision")
        assert request("status") is True
        upload("allowed")
        denied = subprocess.run(["runuser", "-u", "linuxcnc", "--", "/usr/bin/python3", "-c", probe, build_socket, "denied"], capture_output=True)
        assert denied.returncode != 0
        verify_sudo_access(helper, password)
        run(str(helper), "disable")
        upload("denied")
        assert request("status") is False
        assert Path("/usr/lib/systemd/system/betterlinuxcnc-cnc-maint@.service").read_text().find("NoNewPrivileges=yes") >= 0
        print("Real systemd socket authentication, password mutation, revocation and repeat provisioning passed")
    finally:
        run(str(helper), "disable")
        run("systemctl", "stop", "betterlinuxcnc-cnc-maint.socket", "betterlinuxcnc-cnc-maint-build.socket")
        installer.unlink()


def verify_sudo_access(helper, maintenance_password):
    """Check the same local CLI, socket, PAM and sudo policy used by the desktop."""
    sudoers = Path("/etc/sudoers")
    original = sudoers.read_bytes()
    policy = Path("/etc/betterlinuxcnc/cnc-admin-sudo")
    admin_password = secrets.token_urlsafe(32)

    record = Path("/var/lib/betterlinuxcnc/cnc-admin-enrollment")
    include = Path("/etc/sudoers.d/betterlinuxcnc-cnc-admin")
    setup = Path("/etc/betterlinuxcnc/startup-configuration/launcher.json")
    if include.exists() or include.is_symlink():
        raise RuntimeError("Unexpected administrator policy on test runner")

    def setup_required():
        reply = run("runuser", "-u", "linuxcnc", "--", str(helper), "request", "admin-setup-required")
        return json.loads(reply.stdout)["setupRequired"]

    def switch(op, password="", allowed=True, caller="linuxcnc"):
        result = subprocess.run(
            ["runuser", "-u", caller, "--", str(helper), "request", f"admin-sudo-{op}"],
            input=password, capture_output=True, text=True, timeout=30,
        )
        assert all(secret not in result.stdout + result.stderr for secret in password.splitlines() if secret)
        if (result.returncode == 0) != allowed:
            raise AssertionError(f"{op} expected allowed={allowed}, include={include.exists()}, "
                                 f"complete={record.read_text().strip() == 'complete'}, "
                                 f"active={'PASSWD: ALL' in policy.read_text()}")
        return json.loads(result.stdout)["enabled"] if allowed else None

    def elevate(allowed):
        result = subprocess.run(
            ["runuser", "-u", "cnc_admin", "--", "sudo", "-S", "-k", "/usr/bin/id", "-u"],
            input=admin_password + "\n", capture_output=True, text=True, timeout=30,
        )
        assert (result.returncode == 0 and result.stdout.strip() == "0") == allowed

    try:
        assert record.read_text() == "pending\n"
        for legacy in ("unissued\n", secrets.token_hex(32) + "\n"):
            record.write_text(legacy)
            run(str(helper), "provision")
            assert record.read_text() == "pending\n"
        credentials = f"{maintenance_password}\n{admin_password}"
        switch("enroll", credentials, allowed=False)
        switch("enable", admin_password, allowed=False)  # Host policy not activated yet.
        # Debian's offline desktop has the standard include directory and
        # no direct appliance policy. Only explicit authenticated setup may link it.
        setup.parent.mkdir(mode=0o755)
        setup.write_text('{"schema_version":1,"mode":"setup"}\n')
        if not any(s.strip() in ("@includedir /etc/sudoers.d", "#includedir /etc/sudoers.d")
                   for s in sudoers.read_text().splitlines()):
            with sudoers.open("ab") as stream:
                stream.write("\n@includedir /etc/sudoers.d\n")
        offline_policy = sudoers.read_bytes()
        audit = subprocess.run(["visudo", "-c"], capture_output=True, text=True, timeout=10)
        if audit.returncode:
            print("Runner pre-existing sudo file metadata warnings:", audit.stderr[:400])
        run("visudo", "-c", "-f", str(sudoers))
        include.write_text("# Local policy\n")
        include.chmod(0o440)
        switch("enroll", credentials, allowed=False)
        assert include.read_text() == "# Local policy\n"
        include.unlink()
        assert switch("status") is False
        assert setup_required() is True
        switch("enroll", f"{secrets.token_urlsafe(32)}\n{admin_password}", allowed=False)
        switch("enroll", credentials, allowed=False, caller="nobody")
        run(str(helper), "disable")
        switch("enroll", credentials, allowed=False)
        run(str(helper), "enable", input=maintenance_password)
        assert setup_required() is True
        switch("enable", maintenance_password, allowed=False)
        switch("enable", admin_password, caller="nobody", allowed=False)
        elevate(False)
        assert not include.exists()
        assert switch("enroll", credentials) is True
        assert include.read_text() == f"@include {policy}\n"
        assert include.stat().st_mode & 0o777 == 0o440
        assert sudoers.read_bytes() == offline_policy
        checked = run("visudo", "-c", "-f", str(sudoers))
        assert f"{include}: parsed OK" in checked.stdout and f"{policy}: parsed OK" in checked.stdout
        assert setup_required() is False
        assert record.read_text() == "complete\n"
        elevate(True)
        run(str(helper), "disable")
        assert switch("status") is False
        elevate(False)
        switch("enable", admin_password, allowed=False)
        run(str(helper), "provision")
        assert switch("status") is False
        switch("disable", maintenance_password, allowed=False)
        run(str(helper), "enable", input=maintenance_password)
        assert switch("status") is False
        switch("enroll", f"{maintenance_password}\n{secrets.token_urlsafe(32)}", allowed=False)
        assert switch("enable", admin_password) is True
        assert switch("disable", admin_password) is False
        elevate(False)
        # Also verify the direct include used after commissioning.
        include.unlink()
        setup.unlink()
        with sudoers.open("ab") as stream:
            stream.write(f"\n@include {policy}\n".encode())
        run("visudo", "-c", "-f", str(sudoers))
        assert switch("status") is False
        # Upgrade an existing password-based installation without an enrollment record.
        record.unlink()
        run(str(helper), "provision")
        assert setup_required() is False
        assert record.read_text() == "complete\n"
        assert switch("enable", admin_password) is True
        assert switch("disable", admin_password) is False
        print("Persistent admin sudo, independent PAM authentication and immediate revocation passed")
    finally:
        include.unlink(missing_ok=True)
        sudoers.write_bytes(original)


if __name__ == "__main__":
    main()
