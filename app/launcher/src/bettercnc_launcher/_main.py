"""Explicit CLI. Defaults belong to the running project, never the home config."""

import argparse
import json
import os
import subprocess
from pathlib import Path

from bettercnc_error_records import install_exception_hooks, report

from ._autostart import GENERATED, run_kiosk_session, start_session
from ._config import load
from ._configuration_lease import configuration_lease
from ._supervisor import RecoveryBlocked, Runtime

MACHINE = Path("/etc/betterlinuxcnc/launcher.json")
SETUP = MACHINE.parent / "startup-configuration" / "launcher.json"
STARTUP_SERVICE = "/usr/lib/betterlinuxcnc/manage-ini/betterlinuxcnc-startup-config"


def _setup_status():
    result = subprocess.run(
        [STARTUP_SERVICE, "status"],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    status = json.loads(result.stdout)
    if status.get("setup") is not True:
        raise ValueError("离线启动配置无效")
    return status


def _run_generated(args):
    with configuration_lease(GENERATED, None):
        status = _setup_status()
        if status.get("runtime") not in ("jog", "ready") or status.get("selected_axis_count") != 5:
            raise ValueError("未通过五轴运行配置校验")
        if Path("/sys/kernel/realtime").read_text().strip() != "1":
            raise ValueError("实机运行需要实时内核")
        subprocess.run(
            ["/usr/sbin/betterlinuxcnc-appliance", "verify-homing"], check=True, timeout=60
        )
        config = load(GENERATED)
        if args.check:
            print(
                json.dumps(
                    {**config.plan(), "runtime": status["runtime"]}, ensure_ascii=False, indent=2
                )
            )
            return 0
        if os.getuid() == 0:
            raise ValueError("实机启动需要普通操作账户")
        os.umask(0o077)
        for name in ("linuxcnc.var", "tool.tbl"):
            path = Path("/var/lib/betterlinuxcnc/machine") / name
            try:
                path.touch(mode=0o600, exist_ok=False)
            except FileExistsError:
                if path.is_symlink() or not path.is_file() or path.stat().st_uid != os.getuid():
                    raise ValueError(f"机床数据文件无效：{path}") from None
        return Runtime(config, keep_alive=not args.once).run()


def main(argv=None):
    install_exception_hooks("launcher")
    parser = argparse.ArgumentParser(description="BetterLinuxCNC 标准库启动编排")
    parser.add_argument("--config", type=Path, help="项目启动配置，默认 ./launcher.json")
    parser.add_argument("--ini", help="覆盖本次启动的 INI 路径")
    parser.add_argument("--check", action="store_true", help="只校验配置和依赖，不启动进程")
    parser.add_argument("--once", action="store_true", help="单次运行，不自动拉起退出的模块")
    session = parser.add_mutually_exclusive_group()
    session.add_argument("--session-start", action="store_true", help=argparse.SUPPRESS)
    session.add_argument("--kiosk-session", action="store_true", help="保持专用 X11 CNC 会话")
    args = parser.parse_args(argv)
    try:
        if args.kiosk_session:
            if args.config == SETUP:
                _setup_status()
                return run_kiosk_session(None)
            return run_kiosk_session(args.config or MACHINE)
        if args.session_start:
            return start_session()
        path = args.config or Path.cwd() / "launcher.json"
        if path.absolute() == GENERATED or path.resolve() == GENERATED:
            if args.ini:
                raise ValueError("生成的机床配置不能覆盖 INI 路径")
            return _run_generated(args)
        use_setup = path in (MACHINE, SETUP) or (args.config is None and not os.path.lexists(path))
        if not args.ini and use_setup and not os.path.lexists(MACHINE) and SETUP.is_file():
            status = _setup_status()
            if status.get("runtime") in ("jog", "ready"):
                return _run_generated(args)
            if args.check:
                print(json.dumps(status, ensure_ascii=False, indent=2))
                return 0
            if os.getuid() == 0:
                raise ValueError("离线配置界面需要普通操作账户")
            os.execv("/usr/bin/betterlinuxcnc", ["betterlinuxcnc"])
        if args.config is not None and not args.config.expanduser().is_file():
            raise ValueError(f"启动配置不存在：{args.config}")
        config_path = path.expanduser().resolve()
        with configuration_lease(config_path, args.ini):
            config = load(config_path, args.ini)
            if args.check:
                print(json.dumps(config.plan(), ensure_ascii=False, indent=2))
                return 0
            with configuration_lease(config_path, str(config.ini)):
                # Resolve again under the final INI lease for external launcher files.
                config = load(config_path, args.ini)
                os.umask(0o077)
                return Runtime(config, keep_alive=not args.once).run()
    except RecoveryBlocked as error:
        report("launcher", "startup_blocked", str(error))
        print(f"无法启动：{error}")
        return 78
    except (subprocess.SubprocessError, OSError, ValueError) as error:
        report("launcher", "startup_error", str(error))
        parser.exit(1, f"无法启动：{error}\n")
