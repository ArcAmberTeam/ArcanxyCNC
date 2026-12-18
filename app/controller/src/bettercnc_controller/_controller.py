"""Single-writer LinuxCNC adapter; no Qt imports or GUI-thread waits."""

import importlib
import math
import os
import time
from collections import deque
from copy import deepcopy
from dataclasses import dataclass

from bettercnc_error_records import report

from . import _orbit
from ._config import AXES, SYSTEMS, Configuration
from ._files import atomic_write, confined_path, tool_table
from ._hal_feedback import HalFeedback
from ._homing_requests import HomingRequests
from ._limit_fault import LimitFault, contacts
from ._received import ACTIVE, ReceivedPrograms
from ._status import observe, offline


@dataclass
class _Step:
    method: str
    args: tuple
    guard: str = "connected"
    expected: object = None
    serial: int | None = None
    sent_at: float = 0.0
    active_result: bool = False
    phase: str | None = None
    required_file: str | None = None
    orbit: _orbit.Segment | None = None


# --------#
# BEGIN: Controller
class Controller:
    """Own NML command/error channels on one worker thread.

    dispatch returns local acceptance, not execution success. poll advances
    commands and reports their lifecycle separately from observed machine state.
    The C extension's send itself can wait up to five seconds for NML receipt;
    callers must serialize *all* methods on a non-GUI worker thread.
    """

    def __init__(self, ini_path=None, module=None, clock=None, cam_inbox=None):
        self._received = ReceivedPrograms(cam_inbox)
        self._homing_requests = HomingRequests(cam_inbox)
        self._cam_job = None
        self._module = module
        self._clock = clock or time.monotonic
        self._hal_feedback = HalFeedback(self._clock) if module is None else None
        self._ini_path = ini_path or os.environ.get("INI_FILE_NAME")
        self._stat = self._command = self._error_channel = self._config = None
        self._closed = False
        self._steps = deque()
        self._action = ""
        self._confirmed_home_serial = None
        self._error_context = {}
        self._jogs = set()
        self._jog_contact = None
        self._limit = None
        self._manual_pending = ""
        self._errors = deque(maxlen=100)
        self._command_state = "idle"
        self._command_message = ""
        self._snapshot = offline("等待 LinuxCNC 状态")

    @property
    def snapshot(self):
        return deepcopy(self._snapshot)

    def _constant(self, name):
        return getattr(self._module, name)

    def _result(self, state, message):
        if state in ("error", "unknown") and self._orbit_active():
            if not self._cancel_orbit():
                state, message = "unknown", "演示停止未确认，请现场急停检查"
        if state in ("error", "unknown"):
            report("controller", "command_" + state, message, self._error_context)
        if (
            self._cam_job
            and self._cam_job["state"] in ACTIVE
            and self._action in ("program.run-received", "machine.home-received")
            and state in ("completed", "error", "unknown")
        ):
            self._update_cam(self._cam_job, state, message)
        if state == "completed" and self._action in ("machine.power-and-home", "machine.home-all"):
            if self._config and self._config.manual_axes and self._automatic_axes_ready():
                self._manual_pending = self._config.manual_axes
                message = "XYZ 已回零，请手动调整旋转轴并确认"
        if self._action == "machine.manual-home-confirm" and state in ("completed", "unknown"):
            self._manual_pending = ""
            if state == "completed":
                self._confirmed_home_serial = self._stat.echo_serial_number
        if (
            state == "completed"
            and self._limit
            and self._action in ("program.stop", "program.resume")
        ):
            if not self._limit.active:
                self._limit = None
            elif self._action == "program.stop":
                self._limit.acknowledged = True
        if (
            self._limit
            and self._limit.recovering
            and state == "completed"
            and self._action == "jog.stop"
        ):
            self._limit = None
        if state == "unknown" and self._limit:
            self._limit.trusted = False
        self._command_state = state
        self._command_message = message
        if state in ("completed", "error", "unknown"):
            self._steps.clear()
        self._publish()

    def _limit_info(self):
        if not self._limit or not self._snapshot["connected"]:
            return None
        return self._limit.snapshot(
            self._snapshot, self._config, not self._steps and not self._jogs
        )

    def _observe_limits(self, previous):
        if not self._config.z_first:
            self._limit = None
            return
        pins = contacts(self._stat, self._config)
        s = self._snapshot
        old = self._limit
        if pins and (not old or not old.active or old.pins != pins):
            self._limit = LimitFault(
                pins,
                previous,
                s,
                self._stat,
                self._config,
                self._jog_contact if self._jogs else None,
            )
            if old:
                self._limit.trusted = False
                if old.context == "program" and not old.acknowledged:
                    self._limit.context = "program"
            self._manual_pending = ""
            if self._command_state == "unknown":
                self._limit.trusted = False
            if self._steps and self._action not in (
                "program.stop",
                "machine.estop",
                "machine.power",
                "jog.stop",
                "spindle.stop",
            ):
                self._result("error", "触发硬限位，后续步骤已取消")
        if self._limit:
            self._limit.observe(pins, s, self._stat, self._module)
            if not pins and (self._limit.acknowledged or self._limit.context == "idle"):
                self._limit = None

    def _publish(self):
        orbit_reason = self._orbit_reason()
        self._snapshot.update(
            orbitDemoFixture=bool(self._config and self._config.orbit_fixture),
            orbitDemoReason=orbit_reason,
            orbitDemoActive=self._orbit_active(),
            limitFault=self._limit_info(),
            manualHomingAxes=list(self._manual_pending),
            camJob=deepcopy(self._cam_job),
            commandState=self._command_state,
            commandMessage=self._command_message,
            errors=list(self._errors),
            capabilities=self._capabilities(),
            homeAllUnavailableReason=self._home_all_unavailable_reason(),
        )
        self._snapshot["capabilities"][_orbit.ACTION] = not orbit_reason

    def _orbit_active(self):
        return bool(self._steps and self._steps[0].orbit is not None)

    def _cancel_orbit(self):
        # Cancel the entire sequence before best-effort stop, including a lost send receipt.
        segment = self._steps[0].orbit
        self._steps.clear()
        self._jogs.discard((0, segment.index))
        try:
            self._command.jog(self._constant("JOG_STOP"), 0, segment.index)
        except Exception:
            return False
        return True

    def _orbit_reason(self, moving=None):
        s = self._snapshot
        if self._closed or not s["connected"]:
            return "控制器未连接"
        if self._limit or not self._switches_clear() or self._manual_pending:
            return "请检查限位、驱动报警和手动回零状态"
        if self._cam_job and self._cam_job["state"] in ACTIVE:
            return "存在 CAM 作业"
        reason = _orbit.reason(s, self._config, self._stat, self._module)
        if reason:
            return reason
        if moving is not None:
            if moving.fixture != self._config.orbit_fixture:
                return "工装方案变化，请重新核实机床状态"
            return moving.check(s, True)
        if self._steps or self._jogs or s["busy"] or s["velocity"] != 0:
            return "请等待机床和命令空闲"
        if self._stat.state != self._constant("RCS_DONE"):
            return "请检查上条机床命令状态"
        if self._config.orbit_fixture:
            if (
                self._action != "machine.manual-home-confirm"
                or self._command_state != "completed"
                or self._confirmed_home_serial != self._stat.echo_serial_number
            ):
                return "请先执行整机回零并现场确认 B/C 零点"
            if any(
                abs(x) > _orbit.PARK_TOL
                for key in ("actualPosition", "commandedPosition")
                for x in s[key][:3]
            ):
                return "假刀演示起点要求 XYZ 机床坐标均为零"
        for key in ("actualPosition", "commandedPosition"):
            if any(abs(s[key][i]) > _orbit.ANGLE_TOL for i in (4, 5)):
                return "演示起点要求 B、C 机床坐标均为 0°"
        return ""

    def _orbit_plan(self, payload):
        reason = self._orbit_reason()
        self._require(not reason, reason)
        fixture = self._config.orbit_fixture
        park = _orbit.verified_park(payload, fixture)
        steps = []
        for move in _orbit.segments(park, self._snapshot, fixture):
            if not steps:
                reason = move.check(self._snapshot, False)
                self._require(not reason, reason)
            step = self._step(
                "jog",
                self._constant("JOG_INCREMENT"),
                0,
                move.index,
                guard="camReady",
                expected=lambda move=move: move.finished(self._snapshot),
            )
            step.orbit = move
            steps.append(step)
        return steps

    def _home_all_unavailable_reason(self):
        if self._capabilities()["machine.home-all"]:
            return ""
        if not self._snapshot["connected"] or self._closed:
            return "回零不可用：LinuxCNC 未连接"
        if self._config and self._config.homing_message:
            return self._config.homing_message
        if self._snapshot["estop"]:
            return "回零不可用：急停未解除"
        if self._config.z_first and not self._switches_clear():
            return "回零不可用：请检查限位开关和驱动报警"
        if not self._snapshot["powered"]:
            return "回零不可用：机床未使能"
        if self._snapshot["busy"] or self._jogs or self._steps:
            return "回零不可用：机床正在运动或等待命令完成"
        return "回零不可用：HOME_SEQUENCE 或轴配置无效"

    def _disconnect(self, message):
        self._confirmed_home_serial = None
        if self._orbit_active():
            self._cancel_orbit()
            self._command_state = "unknown"
            self._command_message = "演示连接中断，请现场确认已停止"
        if self._snapshot.get("connected") or self._snapshot.get("message") != message:
            report("controller", "connection_lost", message, self._error_context)
        if self._cam_job and self._cam_job["state"] in ACTIVE:
            try:
                self._update_cam(self._cam_job, "unknown", "连接中断；加工结果未知，不会重放")
            except (OSError, ValueError):
                self._cam_job.update(
                    state="unknown", message="作业记录写入失败；结果未知，不会重放"
                )
        if self._steps or self._jogs:
            self._command_state = "unknown"
            self._command_message = "连接中断；命令结果未知，重连后不会重放"
        self._steps.clear()
        self._jogs.clear()
        self._manual_pending = ""
        self._stat = self._command = self._error_channel = None
        if self._hal_feedback is not None:
            self._hal_feedback.close()
        if self._limit:
            self._limit.trusted = False
        self._snapshot = offline(message)
        self._publish()

    def _refresh(self, advance):
        if self._closed:
            return self.snapshot
        try:
            if self._module is None:
                self._module = importlib.import_module("linuxcnc")
            if self._stat is None:
                self._stat = self._module.stat()
                self._command = self._module.command()
                self._error_channel = self._module.error_channel()
            self._stat.poll()
            actual_ini = getattr(self._stat, "ini_filename", None)
            path = self._ini_path or actual_ini
            if (
                self._ini_path
                and actual_ini
                and os.path.realpath(self._ini_path) != os.path.realpath(actual_ini)
            ):
                raise ValueError("运行中的 LinuxCNC 配置与所选 INI 不一致")
            if self._config is None or self._config.path != (
                os.path.realpath(path) if path else None
            ):
                self._config = Configuration(self._module, path)
            previous = self._snapshot
            self._snapshot = observe(self._stat, self._module, self._config)
            self._observe_limits(previous)
            rpm, geometry = (
                self._hal_feedback.read(self._config.kinematics_model)
                if self._hal_feedback is not None
                else (None, {})
            )
            self._snapshot.update(spindleFeedbackRpm=rpm, rtcpGeometry=geometry)
            if not self._snapshot["powered"] or self._snapshot["estop"]:
                self._confirmed_home_serial = None
                self._jogs.clear()
            if self._manual_pending and not self._manual_context():
                self._manual_pending = ""
                if self._jogs and self._action != "jog.stop":
                    self.stop_jog()
                    return self.snapshot
                if self._steps:
                    self._result("error", "手动回零条件已变化，取消后续操作")
            if self._config.joints and self._config.joints != self._stat.joints:
                raise ValueError("INI 与运行中的 joint 数量不一致")
            # Bound work and retained history; only this owner consumes errors.
            for _ in range(32):
                error = self._error_channel.poll()
                if not error:
                    break
                kind, message = error
                is_error = kind in (self._constant("NML_ERROR"), self._constant("OPERATOR_ERROR"))
                self._errors.append({"kind": int(kind), "message": str(message), "error": is_error})
                if is_error:
                    self._confirmed_home_serial = None
                if is_error and self._limit:
                    self._limit.trusted = False
                if is_error and self._manual_pending:
                    self._manual_pending = ""
                    if self._jogs and self._action != "jog.stop":
                        self.stop_jog()
                        return self.snapshot
                if is_error and not self._steps:
                    report("controller", "native_error", str(message), {"action": self._action})
                if is_error and self._steps:
                    self._result("error", str(message))
            cam_active = self._cam_job and self._cam_job["state"] in ACTIVE
            if self._orbit_active():
                current = self._steps[0]
                reason = self._orbit_reason(current.orbit)
                if reason:
                    self._result("error", reason)
                elif self._clock() - current.sent_at > 10:
                    self._result("unknown", "演示转位超时，取消剩余动作")
            if self._steps and (
                cam_active
                or self._action
                in ("program.home-and-run", "program.run-homed", "machine.power-and-home")
            ):
                step = self._steps[0]
                waiting_for_reset = step.guard == "homeReset"
                waiting_for_power = step.guard == "cyclePower" or waiting_for_reset
                if (
                    (self._snapshot["estop"] and not waiting_for_reset)
                    or (not self._snapshot["powered"] and not waiting_for_power)
                    or (step.required_file and self._snapshot["file"] != step.required_file)
                    or (step.phase != "homing" and not all(self._snapshot["homed"]))
                ):
                    self._result("error", "程序或机床状态已变化，取消后续步骤")
                elif cam_active and self._snapshot["busy"] and step.method == "auto":
                    if self._cam_job["state"] != "running":
                        self._update_cam(self._cam_job, "running", "加工中")
            if advance:
                self._advance()
            self._publish()
        except Exception as error:
            self._disconnect(f"LinuxCNC 不可用：{error}")
        return self.snapshot

    def poll(self):
        return self._refresh(True)

    def _require(self, condition, message):
        if not condition:
            raise ValueError(message)

    def _guard(self, name):
        if (
            self._config
            and self._config.orbit_fixture
            and name in ("homeReset", "cyclePower", "homing", "manualHome")
        ):
            self._require(
                not _orbit.tool_reason(self._snapshot), "假刀回零要求刀号为零、主轴和冷却停止"
            )
        if name == "homeReset":
            s = self._snapshot
            self._require(s["connected"] and s["taskState"] == "estop", "机床急停状态已变化")
            self._require(not s["powered"] and not s["busy"] and not self._jogs, "机床必须停止")
            self._require(not s["limitOverride"] and s["spindleDirection"] == 0, "回零条件已变化")
            self._require(
                self._config.can_home_all(), self._config.homing_message or "回零配置无效"
            )
            return
        if name == "cyclePower":
            s = self._snapshot
            self._require(s["connected"] and not s["estop"], "请先解除急停")
            self._require(s["taskState"] in ("off", "estop-reset"), "机床未就绪")
            self._require(not s["busy"] and not self._jogs, "机床必须空闲")
            return
        if name == "manualHome":
            self._guard("homing")
            self._require(self._manual_context(), "手动回零条件不满足")
            return
        if name == "homing":
            self._guard("idle")
            if self._config.z_first:
                self._require(self._switches_clear(), "请先检查限位开关和驱动报警")
            self._require(not self._snapshot["limitOverride"], "回零禁止限位覆盖")
            self._require(self._snapshot["spindleDirection"] == 0, "回零要求主轴已停止")
            self._require(
                self._config.can_home_all(), self._config.homing_message or "回零配置无效"
            )
            return
        if name in ("camReady", "camSetup"):
            self._guard("homedIdle")
            if self._config.z_first:
                self._require(self._switches_clear(), "限位开关或驱动报警异常")
            self._require(
                bool(self._snapshot["homed"]) and all(self._snapshot["homed"]),
                "自动加工要求全部 joint 已回零",
            )
            self._require(not self._snapshot["limitOverride"], "自动加工禁止限位覆盖")
            self._require(
                not any(
                    joint.get("min_hard_limit") or joint.get("max_hard_limit")
                    for joint in self._stat.joint
                ),
                "机床触发硬限位",
            )
            if name == "camReady":
                self._require(not self._snapshot["blockDelete"], "自动加工不允许跳过带 / 的程序行")
            return
        s = self._snapshot
        self._require(s["connected"], "LinuxCNC 未连接，拒绝命令")
        if name == "connected":
            return
        self._require(s["powered"] and not s["estop"], "必须先解除急停并开启机床电源")
        if name == "jog" and self._config.commissioning_jog:
            self._require(
                self._jog_setup_clear(), "低速调试需要未回零的关节模式、无报警和限位、主轴停止"
            )
        if name in ("idle", "homedIdle", "jog"):
            self._require(not s["busy"] and not self._jogs, "机床必须空闲")
        if name in ("homedIdle", "homed"):
            self._require(self._homed(), "必须先完成全部 joint 回零")
        if name == "paused":
            self._require(s["mode"] == "auto" and s["paused"], "程序没有暂停")
        if name == "running":
            self._require(s["mode"] == "auto" and s["busy"] and not s["paused"], "程序没有运行")

    def _homed(self):
        return bool(
            self._config
            and not self._manual_pending
            and (not self._config.dedicated_homing or not self._config.homing_message)
            and (
                (self._config.no_force_homing and not self._config.dedicated_homing)
                or (self._snapshot["homed"] and all(self._snapshot["homed"]))
            )
        )

    def _number(self, value, name, minimum=None, maximum=None):
        self._require(not isinstance(value, bool), name + " 必须是有限数值")
        try:
            value = float(value)
        except (ValueError, TypeError):
            raise ValueError(name + " 必须是有限数值") from None
        self._require(math.isfinite(value), name + " 必须是有限数值")
        self._require(minimum is None or value >= minimum, name + " 低于允许范围")
        self._require(maximum is None or value <= maximum, name + " 超过允许范围")
        return value

    def _axis(self, payload):
        axis = str(payload.get("axis", "")).upper()
        self._require(axis in self._snapshot["axes"], "必须明确指定配置中存在的轴")
        return axis

    def _boolean(self, payload, current):
        value = payload.get("enabled", payload.get("value", not current))
        self._require(isinstance(value, bool), "开关值必须是布尔值")
        return value

    def _step(self, method, *args, guard="connected", expected=None, active_result=False):
        return _Step(method, args, guard, expected, active_result=active_result)

    def _mode_steps(self, mode, guard, *, force=False):
        self._require(mode in ("manual", "mdi", "auto"), "无效任务模式")
        if not force and self._snapshot["mode"] == mode:
            return []
        return [
            self._step(
                "mode",
                self._constant("MODE_" + mode.upper()),
                guard=guard,
                expected=lambda: self._snapshot["mode"] == mode,
            )
        ]

    def _motion_steps(self, mode, guard, *, force=False):
        self._require(mode in ("joint", "world"), "无效运动模式")
        target = self._constant("TRAJ_MODE_FREE" if mode == "joint" else "TRAJ_MODE_TELEOP")
        if not force and self._stat.motion_mode == target:
            return []
        return [
            self._step(
                "teleop_enable",
                int(mode == "world"),
                guard=guard,
                expected=lambda: self._stat.motion_mode == target,
            )
        ]

    def _advance(self):
        if not self._steps:
            return
        step = self._steps[0]
        if step.serial is not None:
            echo = self._stat.echo_serial_number
            elapsed = self._clock() - step.sent_at
            if echo > step.serial:
                self._result("unknown", "发现其他命令写入；当前命令结果未知，后续步骤已取消")
                return
            if echo == step.serial:
                if self._stat.state == self._constant("RCS_ERROR"):
                    self._result("error", "LinuxCNC 拒绝命令：" + self._action)
                    return
                confirmed = step.expected is None or step.expected()
                done = self._stat.state == self._constant("RCS_DONE")
                if confirmed and (done or step.active_result):
                    if step.orbit is not None:
                        self._jogs.discard((0, step.orbit.index))
                    if step.method == "abort":
                        self._jogs.clear()
                    elif step.method == "jog" and step.args[0] == self._constant("JOG_STOP"):
                        self._jogs.discard((step.args[1], step.args[2]))
                    self._steps.popleft()
                    if self._steps and step.orbit and step.orbit.index >= 4:
                        # Retain the original XYZ readings throughout the entire rotary sequence.
                        self._steps[0].orbit.locked = step.orbit.locked
                    if not self._steps:
                        self._result("completed", "LinuxCNC 已确认命令：" + self._action)
                        return
                elif elapsed > self._config.homing_timeout and step.phase == "homing":
                    self._result("unknown", "回零超时，取消后续加工；请检查实际机床状态")
                    return
                elif elapsed > 10 and (
                    not self._snapshot["busy"] or (done and step.phase != "homing")
                ):
                    self._result("unknown", "未能确认命令结果；不会重试：" + self._action)
                    return
                else:
                    return
            elif elapsed > 10:
                self._result("unknown", "未收到命令回执；不会重试：" + self._action)
                return
            else:
                return
            step = self._steps[0]
        try:
            self._guard(step.guard)
            if step.orbit is not None:
                move = step.orbit
                reason = self._orbit_reason(move) or move.check(self._snapshot, False)
                self._require(not reason, reason)
                self._require(self._snapshot["velocity"] == 0, "转台尚未停稳")
                delta = move.end[move.index] - self._snapshot["commandedPosition"][move.index]
                self._require(
                    0 < abs(delta) <= _orbit.MAX_INCREMENT + _orbit.ANGLE_TOL, "演示步长超出范围"
                )
                step.args += (
                    math.copysign(_orbit.speed(move.index, move.fixture), delta),
                    abs(delta),
                )
            if step.required_file is not None:
                self._require(self._snapshot["file"] == step.required_file, "加工程序已变化")
                if step.method == "auto":
                    self._require(self._snapshot["mode"] == "auto", "机床未进入自动模式")
            # Only the next confirmed step is sent. No wait_complete is used.
            previous_serial = self._command.serial
            getattr(self._command, step.method)(*step.args)
            step.serial = self._command.serial
            if (
                self._cam_job
                and self._cam_job["state"] in ACTIVE
                and self._action in ("program.run-received", "machine.home-received")
            ):
                self._update_cam(
                    self._cam_job,
                    step.phase or ("starting" if step.method == "auto" else "loading"),
                    "等待 LinuxCNC 确认",
                )
            step.sent_at = self._clock()
            if step.serial <= previous_serial:
                self._result("unknown", "命令发送未生成可确认的序号；不会重试")
                return
            self._command_state = "pending" if len(self._steps) > 1 else "sent"
            self._command_message = "等待 LinuxCNC 确认：" + self._action
            if step.method == "jog" and step.args[0] != self._constant("JOG_STOP"):
                self._jogs.add((step.args[1], step.args[2]))
                index = step.args[2]
                labels = [a for a, js in self._config.joint_map.items() if js == [index]]
                axis = (labels[0] if len(labels) == 1 else "?") if step.args[1] else AXES[index]
                self._jog_contact = axis + ("+" if step.args[3] > 0 else "-")
                if self._limit:
                    self._limit.trusted = False
                    self._limit.recovering = True
            if self._limit and self._action in ("program.resume", "program.stop"):
                self._limit.trusted = False
        except ValueError as error:
            self._result("error", str(error))
        except Exception as error:
            self._result("unknown", f"命令发送结果未知；不会重试：{error}")

    def dispatch(self, action, payload=None):
        if not isinstance(action, str) or (payload is not None and not isinstance(payload, dict)):
            self._result("error", "命令格式无效")
            return False
        payload = dict(payload or {})
        # Never advance an old start command while handling a stop/release.
        if action == "jog.stop":
            self.stop_jog()
            return self._snapshot["connected"]
        self._refresh(False)
        aliases = {
            "estop": "machine.estop",
            "power": "machine.power",
            "spindle.cw": "spindle.forward",
            "spindle.ccw": "spindle.reverse",
            "mdi.go": "mdi.execute",
            "feed.override": "override.feed",
            "rapid.override": "override.rapid",
            "spindle.override": "override.spindle",
            "max-velocity": "velocity.max",
        }
        action = aliases.get(action, action)
        previous_error_context = self._error_context
        self._error_context = {
            "action": action,
            **{
                key: payload[key]
                for key in ("axis", "joint", "mode", "velocity", "increment", "direction")
                if key in payload
            },
            **{key: self._snapshot.get(key) for key in ("motionMode", "powered", "estop", "busy")},
        }
        try:
            self._guard("connected")
            if action == "limit.acknowledge":
                fault = self._limit
                self._require(
                    fault and fault.id == payload.get("id") and fault.context != "program",
                    "限位状态已变化",
                )
                self._require(not self._jogs, "请先停止点动")
                fault.acknowledged = True
                fault.trusted = False
                if not fault.active:
                    self._limit = None
                self._publish()
                return True
            if self._config.commissioning_jog:
                self._require(
                    action
                    in (
                        "machine.estop",
                        "machine.power",
                        "program.stop",
                        "spindle.stop",
                        "jog.start",
                    ),
                    "低速调试仅允许长按点动和安全操作",
                )
            emergency = (
                action in ("program.stop", "spindle.stop")
                or action == "machine.estop"
                or (action == "machine.power" and self._snapshot["powered"])
            )
            if self._steps and not emergency:
                raise ValueError("上一条命令尚未确认")
            if emergency:
                if self._orbit_active():
                    self._cancel_orbit()
                if self._cam_job and self._cam_job["state"] in ACTIVE:
                    self._update_cam(
                        self._cam_job,
                        "unknown",
                        "收到停止或联锁请求；不再续发加工步骤，请检查实际机床状态",
                    )
                self._steps.clear()
            if emergency:
                self._manual_pending = ""
            elif self._manual_pending:
                allowed = ("machine.manual-home-confirm", "machine.manual-home-cancel", "jog.start")
                self._require(
                    action in allowed,
                    "请先完成或取消手动回零",
                )
            steps = self._plan(action, payload)
            self._steps = deque(steps)
            self._action = action
            if not steps:
                self._result("completed", "机床已处于请求状态")
                return True
            self._command_state = "pending"
            self._command_message = "命令已接受：" + action
            self._advance()
            self._publish()
            return self._command_state not in ("error", "unknown")
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError) as error:
            # Rejection cannot silently discard a previously accepted command.
            if self._steps:
                report("controller", "command_rejected", str(error), self._error_context)
                self._error_context = previous_error_context
                self._errors.append({"kind": 0, "error": True, "message": str(error)})
                self._publish()
            else:
                self._result("error", str(error))
            return False

    def received_status(self, transfer_id):
        """Read durable execution state; never replay or resume a stored job."""
        if self._cam_job and self._cam_job.get("transferId") == transfer_id:
            return deepcopy(self._cam_job)
        return self._received.status(transfer_id)

    def _update_cam(self, record, state, message):
        store = self._homing_requests if record.get("kind") == "homing" else self._received
        store.update(record, state, message)

    def _cam_idle(self):
        self._require(not self._limit, "请先处理限位故障")
        self._require(not self._steps and not self._jogs, "上一条命令尚未完成")
        self._require(not self._cam_job or self._cam_job["state"] not in ACTIVE, "已有 CAM 作业")

    def _can_set_block_delete(self):
        s = self._snapshot
        return (
            s["connected"]
            and not self._steps
            and not self._jogs
            and not self._manual_pending
            and not self._limit
            and not s["busy"]
            and not s["paused"]
            and s["velocity"] == 0
            and self._stat.state == self._constant("RCS_DONE")
            and not (self._cam_job and self._cam_job["state"] in ACTIVE)
        )

    def _homing_setup(self, clearance_confirmed, *, power_on, reset_estop=False):
        if self._config and self._config.orbit_fixture:
            reason = _orbit.tool_reason(self._snapshot)
            self._require(not reason, reason)
        self._require(clearance_confirmed is True, "必须确认当前装夹下的全部回零路径无干涉")
        reset = reset_estop and self._snapshot["estop"]
        enable = power_on and not self._snapshot["powered"]
        self._guard("homeReset" if reset else "cyclePower" if enable else "idle")
        self._require(not self._snapshot["limitOverride"], "回零禁止限位覆盖")
        self._require(self._snapshot["spindleDirection"] == 0, "回零要求主轴已停止")
        self._require(self._config.can_home_all(), self._config.homing_message or "回零配置无效")
        steps = []
        if reset:
            steps.append(
                self._step(
                    "state",
                    self._constant("STATE_ESTOP_RESET"),
                    guard="homeReset",
                    expected=lambda: (
                        not self._snapshot["estop"]
                        and self._snapshot["taskState"] in ("off", "estop-reset")
                    ),
                )
            )
        if enable:
            steps.append(
                self._step(
                    "state",
                    self._constant("STATE_ON"),
                    guard="cyclePower",
                    expected=lambda: self._snapshot["powered"],
                )
            )
        steps += self._mode_steps("manual", "homing", force=enable)
        steps += self._motion_steps("joint", "homing", force=enable)
        for step in steps:
            step.phase = "homing"
        return steps

    def _automatic_axes_ready(self):
        return all(self._snapshot["homed"][j] for j in self._config.home_all_joints)

    def _jog_setup_clear(self):
        s = self._snapshot
        return (
            s["connected"]
            and s["motionMode"] == "joint"
            and len(s["homed"]) == 5
            and not any(s["homed"])
            and not s["limitOverride"]
            and s["spindleDirection"] == 0
            and self._stat.joints == 5
            and self._switches_clear()
        )

    def _switches_clear(self):
        return not any(
            j.get("min_hard_limit") or j.get("max_hard_limit") or j.get("fault")
            for j in self._stat.joint[: self._stat.joints]
        )

    def _manual_context(self):
        s = self._snapshot
        return bool(
            self._manual_pending
            and self._config
            and self._manual_pending == self._config.manual_axes
            and self._config.can_home_all()
            and s["connected"]
            and s["powered"]
            and not s["estop"]
            and s["mode"] == "manual"
            and (
                s["motionMode"] == "joint"
                or (self._action == "machine.manual-home-confirm" and all(s["homed"]))
            )
            and self._automatic_axes_ready()
            and s["angularUnits"] == 1
            and not s["limitOverride"]
            and s["spindleDirection"] == 0
            and self._switches_clear()
        )

    def _staged_home(self, steps):
        self._require(
            self._snapshot["axes"] == list("XYZ" + self._config.manual_axes),
            "实机轴与回零方案不匹配",
        )
        self._require(self._switches_clear(), "请先检查限位开关和驱动报警")
        clear = self._step(
            "unhome", -1, guard="homing", expected=lambda: not any(self._snapshot["homed"])
        )
        clear.phase = "homing"
        return [*steps, clear, self._home_all_step()]

    def _confirm_manual(self, payload):
        self._guard("manualHome")
        self._require(payload.get("confirmed") is True and len(payload) == 1, "请明确确认零点")
        self._require(not any(self._snapshot["homed"][3:]), "旋转轴状态已改变，请重新回零")
        steps = []
        for axis in self._manual_pending:
            joint = self._config.joint_map[axis][0]
            step = self._step(
                "home",
                joint,
                guard="manualHome",
                expected=lambda j=joint: (
                    all(self._snapshot["homed"][: j + 1]) and not self._snapshot["busy"]
                ),
            )
            step.phase = "homing"
            steps.append(step)
        return steps

    def _home_all_step(self):
        step = self._step(
            "home",
            -1,
            guard="homing",
            expected=lambda: self._automatic_axes_ready() and not self._snapshot["busy"],
        )
        step.phase = "homing"
        return step

    def _cam_home_steps(self, clearance_confirmed, *, power_on=False):
        steps = self._homing_setup(clearance_confirmed, power_on=power_on)
        self._require(
            set(self._config.home_all_joints) == set(range(self._stat.joints)),
            "自动回零要求全部 joint 均配置 HOME_SEQUENCE",
        )
        unhome = self._step(
            "unhome", -1, guard="homing", expected=lambda: not any(self._snapshot["homed"])
        )
        unhome.phase = "homing"
        return [*steps, unhome, self._home_all_step()]

    def _run_file_steps(self, path, *, after_homing):
        steps = self._mode_steps("auto", "camReady", force=after_homing)
        steps.append(
            self._step(
                "auto",
                self._constant("AUTO_RUN"),
                0,
                guard="camReady",
                expected=lambda: not self._snapshot["busy"],
            )
        )
        for step in steps:
            step.required_file = path
        return steps

    def homing_status(self, operation_id):
        """Read a standalone homing receipt without replaying any command."""
        if self._cam_job and self._cam_job.get("operationId") == operation_id:
            return deepcopy(self._cam_job)
        return self._homing_requests.status(operation_id)

    def start_homing(self, operation_id, *, clearance_confirmed=False):
        """Explicit, durable standalone homing; never load or start a program."""
        previous = self.homing_status(operation_id)
        if previous is not None:
            return previous
        self._refresh(False)
        self._cam_idle()
        self._cam_job = self._homing_requests.reserve(operation_id)
        self._action = "machine.home-received"
        try:
            self._steps = deque(self._cam_home_steps(clearance_confirmed))
            self._command_state = "pending"
            self._advance()
        except (ValueError, OSError, RuntimeError) as error:
            self._result("error", str(error))
        self._publish()
        return deepcopy(self._cam_job)

    def cancel_cam(self, identifier, *, homing=False):
        """Cancel only the identified active job; never stop an unrelated task."""
        record = self.homing_status(identifier) if homing else self.received_status(identifier)
        if record is None or record["state"] not in ACTIVE:
            return record
        key = "operationId" if homing else "transferId"
        self._require(
            self._cam_job and self._cam_job.get(key) == identifier,
            "作业不属于当前控制会话，不能取消其他运动",
        )
        self.dispatch("program.stop")
        return deepcopy(self._cam_job)

    def start_received(
        self,
        transfer_id,
        *,
        home_first=False,
        clearance_confirmed=False,
        machining_confirmed=False,
        disable_block_delete=False,
        power_on=False,
    ):
        """Load and run one verified inbox program, with durable at-most-once intent."""
        self._require(type(disable_block_delete) is bool, "disableBlockDelete 必须是布尔值")
        self._require(type(power_on) is bool and (not power_on or home_first), "无效启动请求")
        self._require(not disable_block_delete or home_first, "仅完整加工可配置跳过标记行")
        previous = self.received_status(transfer_id)
        if previous is not None:
            self._require(
                (previous.get("kind") == "home-and-run") == home_first,
                "transferId 已用于不同的执行流程",
            )
            self._require(
                previous.get("disableBlockDelete", False) == disable_block_delete,
                "transferId 已用于不同的标记行设置",
            )
            return previous
        self._refresh(False)
        self._cam_idle()
        record = self._received.reserve(
            transfer_id, home_first=home_first, disable_block_delete=disable_block_delete
        )
        self._cam_job = record
        self._action = "program.run-received"
        try:
            if home_first:
                self._require(machining_confirmed is True, "必须确认工件坐标、刀具及加工准备")
                if power_on and not disable_block_delete:
                    self._require(not self._snapshot["blockDelete"], "请先关闭跳过标记行")
                steps = self._cam_home_steps(clearance_confirmed, power_on=power_on)
            else:
                self._guard("camReady")
                steps = []
            path = confined_path(record["path"])
            if disable_block_delete:
                # Confirm the setting after homing and before loading any NC file.
                # All normal CAM interlocks except the setting being cleared still apply.
                steps.append(
                    self._step(
                        "set_block_delete",
                        0,
                        guard="camSetup",
                        expected=lambda: not self._snapshot["blockDelete"],
                    )
                )
            steps += [
                self._step(
                    "program_open",
                    path,
                    guard="camReady",
                    expected=lambda: self._snapshot["file"] == path,
                )
            ]
            steps += self._run_file_steps(path, after_homing=home_first)
            self._steps = deque(steps)
            self._command_state = "pending"
            self._advance()
        except (ValueError, OSError, RuntimeError) as error:
            self._result("error", str(error))
        self._publish()
        return deepcopy(self._cam_job)

    def _plan(self, action, payload):
        s, config = self._snapshot, self._config
        if action == _orbit.ACTION:
            return self._orbit_plan(payload)
        if self._limit:
            info = self._limit_info()
            if action == "jog.start" and info["canRetreat"] and payload == {"limitId": info["id"]}:
                plan = info["plan"]
                self._guard("homedIdle")
                self._require(self._switches_clear(), "请检查限位开关和驱动报警")
                return [
                    self._step(
                        "jog",
                        self._constant("JOG_INCREMENT"),
                        0,
                        AXES.index(plan["axis"]),
                        plan["direction"] * plan["speed"],
                        plan["distance"],
                        guard="homedIdle",
                        active_result=True,
                    )
                ]
            self._require(
                action in ("program.stop", "spindle.stop")
                or (action == "machine.estop" and self._boolean(payload, s["estop"]))
                or (action == "machine.power" and not self._boolean(payload, s["powered"]))
                or (
                    action == "program.resume"
                    and info["canResume"]
                    and payload == {"limitId": info["id"]}
                    and self._switches_clear()
                ),
                "请先处理限位故障，位置丢失后必须重新回零",
            )
        elif "limitId" in payload:
            raise ValueError("限位故障已变化")
        if action == "machine.estop":
            enabled = self._boolean(payload, s["estop"])
            target = self._constant("STATE_ESTOP" if enabled else "STATE_ESTOP_RESET")
            return [self._step("state", target, expected=lambda: self._stat.task_state == target)]
        if action == "machine.debug":
            self._require(not s["busy"] and not self._jogs, "运行时不能修改调试标志")
            value = payload.get("value")
            self._require(
                type(value) is int and 0 <= value <= 2147483647,
                "调试标志必须是 0 到 2147483647 的整数",
            )
            return [self._step("debug", value, expected=lambda: self._snapshot["debug"] == value)]
        if action == "machine.power":
            enabled = self._boolean(payload, s["powered"])
            self._require(not enabled or not s["estop"], "急停未解除，不能开启电源")
            if enabled and config.commissioning_jog:
                self._require(self._jog_setup_clear(), "请先检查调试状态、限位和驱动报警")
            target = self._constant("STATE_ON" if enabled else "STATE_OFF")
            return [self._step("state", target, expected=lambda: self._stat.task_state == target)]
        if action == "machine.manual-home-confirm":
            return self._confirm_manual(payload)
        if action == "machine.manual-home-cancel":
            self._require(self._manual_pending and not self._jogs, "请先停止点动")
            self._manual_pending = ""
            return []
        if action == "machine.power-and-home" or (config.z_first and action == "machine.home-all"):
            self._cam_idle()
            steps = self._homing_setup(
                payload.get("clearanceConfirmed"),
                power_on=action == "machine.power-and-home",
                reset_estop=not config.z_first,
            )
            if config.z_first:
                return self._staged_home(steps)
            return [*steps, self._home_all_step()]
        if action == "program.run-homed":
            self._cam_idle()
            self._guard("camReady")
            self._require(config.z_first and config.manual_axes, "该方案需要自动回零启动")
            self._require(self._switches_clear(), "限位开关或驱动报警异常")
            self._require(s["file"] and payload.get("file") == s["file"], "加工程序已变化")
            return self._run_file_steps(s["file"], after_homing=False)
        if action == "program.home-and-run":
            path = s["file"]
            self._require(bool(path), "请先选择加工程序")
            self._require(payload.get("file") == path, "加工程序已变化，请重新启动")
            self._cam_idle()
            self._require(not s["blockDelete"], "自动加工不允许跳过带 / 的程序行")
            steps = self._cam_home_steps(True, power_on=True)
            for step in steps:
                step.required_file = path
            return steps + self._run_file_steps(path, after_homing=True)
        if action == "program.stop":
            return [self._step("abort", expected=lambda: not self._snapshot["busy"])]
        if action in ("program.run", "program.run-line", "program.step"):
            if action == "program.step" and s["paused"]:
                self._guard("paused")
                return [
                    self._step(
                        "auto", self._constant("AUTO_STEP"), guard="paused", active_result=True
                    )
                ]
            self._guard("homedIdle")
            self._require(bool(s["file"]), "尚未打开加工程序")
            line = self._number(payload.get("line", 0), "起始行", 0)
            self._require(line.is_integer(), "起始行必须是整数")
            if action == "program.run-line":
                self._require(line >= 1, "必须明确指定起始行")
            steps = self._mode_steps("auto", "homedIdle")
            args = (
                (self._constant("AUTO_STEP"),)
                if action == "program.step"
                else (self._constant("AUTO_RUN"), int(line))
            )
            steps.append(
                self._step(
                    "auto",
                    *args,
                    guard="homedIdle",
                    active_result=True,
                    expected=lambda: (
                        self._snapshot["busy"] or self._stat.state == self._constant("RCS_DONE")
                    ),
                )
            )
            return steps
        if action in ("program.pause", "program.resume"):
            guard = "running" if action == "program.pause" else "paused"
            self._guard(guard)
            paused = action == "program.pause"
            return [
                self._step(
                    "auto",
                    self._constant("AUTO_PAUSE" if paused else "AUTO_RESUME"),
                    guard=guard,
                    active_result=True,
                    expected=lambda: self._snapshot["paused"] == paused,
                )
            ]
        if action in ("program.optional", "program.block-delete"):
            if action == "program.block-delete":
                self._require(self._can_set_block_delete(), "请在机床空闲时更改程序段跳过")
            key, method = (
                ("optionalStop", "set_optional_stop")
                if action == "program.optional"
                else ("blockDelete", "set_block_delete")
            )
            value = self._boolean(payload, s[key])
            return [self._step(method, int(value), expected=lambda: self._snapshot[key] == value)]
        if action == "machine.mode":
            self._guard("idle")
            mode = payload.get("mode")
            self._require(mode in ("manual", "mdi"), "界面任务模式必须是 manual 或 mdi")
            if mode == "mdi":
                self._guard("homedIdle")
            return self._mode_steps(mode, "homedIdle" if mode == "mdi" else "idle")
        if action in ("mode.joint", "mode.world", "motion.mode"):
            mode = payload.get("mode") if action == "motion.mode" else action.split(".")[1]
            guard = "homedIdle" if mode == "world" else "idle"
            self._guard(guard)
            return self._mode_steps("manual", guard) + self._motion_steps(mode, guard)
        if action in ("home", "unhome", "machine.home", "machine.unhome") or action.startswith(
            ("machine.home-", "machine.unhome-")
        ):
            self._guard("idle")
            home = action.startswith("machine.home") or action == "home"
            axis = action.rsplit("-", 1)[-1]
            if "joint" in payload:
                joint = self._number(payload["joint"], "joint", 0, self._stat.joints - 1)
                self._require(joint.is_integer(), "joint 必须是整数")
                joints = [int(joint)]
                self._require(
                    (config.home_sequences.get(int(joint)) or 0) >= 0, "同步回零组必须使用全部回零"
                )
            elif axis == "all":
                joints = [-1]
            else:
                self._require(axis in s["axes"], "轴不存在")
                joints = config.joint_map.get(axis, [])
                self._require(bool(joints), "当前运动学没有已知的轴与 joint 映射")
                self._require(
                    all((config.home_sequences.get(j) or 0) >= 0 for j in joints),
                    "同步回零组必须使用全部回零",
                )
            method = "home" if home else "unhome"
            if home:
                requested = config.home_all_joints if joints == [-1] else joints
                self._require(
                    config.can_home_all() if joints == [-1] else config.can_home(requested),
                    config.homing_message or "回零未配置：所选 joint 或 HOME_SEQUENCE 集合无效",
                )
            steps = self._mode_steps("manual", "idle") + self._motion_steps("joint", "idle")
            for joint in joints:
                indices = (
                    list(config.home_all_joints)
                    if joint == -1 and home
                    else list(range(self._stat.joints))
                    if joint == -1
                    else [joint]
                )
                steps.append(
                    self._step(
                        method,
                        joint,
                        guard="idle",
                        expected=lambda indices=indices: (
                            all(self._snapshot["homed"][j] == home for j in indices)
                            and not any(
                                state.get("homing", False)
                                for state in self._stat.joint[: self._stat.joints]
                            )
                        ),
                    )
                )
                if home:
                    steps[-1].phase = "homing"
            return steps
        if action in ("jog.start", "machine.jog-plus", "machine.jog-minus"):
            self._guard("jog")
            self._require(
                not config.z_first or config.commissioning_jog or config.can_home_all(),
                config.homing_message,
            )
            direction = (
                payload.get("direction")
                if action == "jog.start"
                else (1 if action.endswith("plus") else -1)
            )
            self._require(
                direction in (-1, 1) and not isinstance(direction, bool), "点动方向必须为 -1 或 1"
            )
            requested_mode = payload.get("mode", s["motionMode"])
            self._require(requested_mode == s["motionMode"], "请求点动模式与真实运动模式不一致")
            world = requested_mode == "world"
            explicit_joint = not world and type(payload.get("axis")) is int
            axis = None if explicit_joint else self._axis(payload)
            self._require(s["motionMode"] in ("joint", "world"), "未知运动模式，不能点动")
            if world:
                self._require(self._homed(), "世界坐标点动要求回零")
                index = AXES.index(axis)
                limit = config.axis_limits[axis]["maxVelocity"]
            else:
                joints = config.joint_map.get(axis, [])
                if explicit_joint:
                    index = int(self._number(payload["axis"], "joint", 0, self._stat.joints - 1))
                elif "joint" in payload:
                    joint = self._number(payload["joint"], "joint", 0, self._stat.joints - 1)
                    self._require(joint.is_integer(), "joint 必须是整数")
                    index = int(joint)
                    self._require(not joints or index in joints, "joint 不属于所选轴")
                else:
                    self._require(
                        len(joints) == 1, "必须有唯一的轴与 joint 映射；不能猜测或单独驱动同步轴"
                    )
                    index = joints[0]
                limit = config.joint_limits.get(index)
            selected = axis
            if explicit_joint and config.z_first:
                selected = next(
                    (a for a, joints in config.joint_map.items() if joints == [index]), None
                )
            if limit and selected in config.jog_targets:
                limit = min(limit, config.jog_targets[selected])
                if not world or self._manual_pending:
                    limit = min(limit, 0.5)
            self._error_context["limit"] = limit
            self._require(limit is not None and limit > 0, "INI 缺少所选轴或 joint 的最大速度")
            velocity = self._number(payload.get("velocity"), "点动速度 (机床单位/秒)", 0, limit)
            self._require(velocity > 0, "点动速度必须大于零")
            increment = self._number(payload.get("increment", 0), "点动步距", 0)
            if config.commissioning_jog:
                self._require(
                    not world and not explicit_joint and not increment and velocity <= 0.5,
                    "低速调试只允许按轴长按点动，速度上限 0.5 mm/s 或 0.5°/s",
                )
            self._require(
                payload.get("manualHoming", False) is bool(self._manual_pending),
                "手动回零阶段已变化，拒绝过期点动",
            )
            if self._manual_pending:
                self._guard("manualHome")
                self._require(
                    axis is not None
                    and axis in self._manual_pending
                    and not world
                    and not increment
                    and velocity <= 0.5
                    and not any(s["homed"][3:]),
                    "手动回零仅允许旋转轴低速连续点动",
                )
            guard = "homedIdle" if world else "jog"
            steps = self._mode_steps("manual", guard) + self._motion_steps(
                "world" if world else "joint", guard
            )
            args = (
                self._constant("JOG_INCREMENT" if increment else "JOG_CONTINUOUS"),
                int(not world),
                index,
                direction * velocity,
            )
            if increment:
                args += (increment,)
            steps.append(self._step("jog", *args, guard=guard, active_result=True))
            return steps
        if action == "mdi.execute":
            return self._mdi_steps(payload.get("text"))
        if action.startswith("machine.zero-G"):
            system = action.removeprefix("machine.zero-")
            self._require(system in SYSTEMS or system == "G92", "无效坐标系")
            text = (
                "G92.1"
                if system == "G92"
                else f"G10 L2 P{SYSTEMS.index(system) + 1} "
                + " ".join(axis + "0" for axis in s["axes"])
                + " R0"
            )
            return self._mdi_steps(text)
        if action in ("machine.touch-off", "machine.zero-selected", "tool.touch-off"):
            axis = self._axis(payload)
            value = self._number(payload.get("value"), "坐标值")
            system = str(payload.get("system", "")).upper()
            self._require(system in SYSTEMS or system == "G92", "必须明确指定坐标系")
            value = self._program_units(value, axis)
            if action == "tool.touch-off" or payload.get("target") == "tool":
                self._require(s["tool"] is not None and s["tool"] > 0, "必须先装载刀具")
                # L10 computes against the active system; L11 uses G59.3.
                active = SYSTEMS[s["g5xIndex"] - 1] if 1 <= s["g5xIndex"] <= 9 else None
                self._require(
                    system == active or system == "G59.3", "刀具对刀仅支持当前坐标系或 G59.3"
                )
                lvalue = 10 if system == active else 11
                text = f"G10 L{lvalue} P{s['tool']} {axis}{value:.12g}"
            else:
                self._require(
                    payload.get("target", "workpiece") in ("workpiece", "fixture"), "无效对刀目标"
                )
                text = (
                    f"G92 {axis}{value:.12g}"
                    if system == "G92"
                    else f"G10 L20 P{SYSTEMS.index(system) + 1} {axis}{value:.12g}"
                )
            steps = self._mdi_steps(text)
            if (action == "tool.touch-off" or payload.get("target") == "tool") and "G43" in s[
                "activeCodes"
            ]:
                # NML reports any nonzero TLO as G43, including G43.1/G43.2.
                # This action deliberately reloads the explicitly touched tool;
                # it cannot infer or preserve an earlier dynamic/H selection.
                steps.append(self._step("mdi", f"G43 H{s['tool']}", guard="homedIdle"))
            return steps
        if action.startswith("spindle."):
            if action == "spindle.stop":
                return [
                    self._step(
                        "spindle",
                        self._constant("SPINDLE_OFF"),
                        0,
                        expected=lambda: self._snapshot["spindleDirection"] == 0,
                    )
                ]
            self._guard("idle")
            steps = self._mode_steps("manual", "idle")
            if action in ("spindle.forward", "spindle.reverse"):
                speed = payload.get("speed", config.default_spindle or abs(s["spindleSpeed"]))
                speed = self._number(speed, "主轴转速 RPM", config.spindle_min, config.spindle_max)
                self._require(speed > 0, "必须明确配置或输入大于零的主轴转速")
                constant = "SPINDLE_FORWARD" if action.endswith("forward") else "SPINDLE_REVERSE"
                steps.append(
                    self._step("spindle", self._constant(constant), speed, 0, guard="idle")
                )
            elif action in ("spindle.increase", "spindle.decrease"):
                self._require(s["spindleDirection"] != 0, "主轴尚未启动")
                steps.append(
                    self._step(
                        "spindle",
                        self._constant(
                            "SPINDLE_INCREASE"
                            if action.endswith("increase")
                            else "SPINDLE_DECREASE"
                        ),
                        0,
                        guard="idle",
                    )
                )
            elif action == "spindle.brake":
                enabled = self._boolean(payload, s["spindleBrake"])
                self._require(not s["spindleDirection"], "主轴旋转时不能操作抱闸")
                steps.append(
                    self._step(
                        "brake",
                        self._constant("BRAKE_ENGAGE" if enabled else "BRAKE_RELEASE"),
                        guard="idle",
                    )
                )
            else:
                raise ValueError("不支持的主轴命令")
            return steps
        if action in ("coolant.flood", "coolant.mist"):
            self._guard("ready")
            key = action.split(".")[1]
            enabled = self._boolean(payload, s[key])
            return [
                self._step(
                    key,
                    self._constant(key.upper() + ("_ON" if enabled else "_OFF")),
                    guard="ready",
                    expected=lambda: self._snapshot[key] == enabled,
                )
            ]
        if action == "machine.override-limits":
            self._require(not config.z_first, "烛龙五轴配置禁止覆盖限位")
            self._guard("idle")
            self._require(
                any(
                    j.get("min_hard_limit", False) or j.get("max_hard_limit", False)
                    for j in self._stat.joint[: self._stat.joints]
                ),
                "没有触发硬限位",
            )
            return self._mode_steps("manual", "idle") + [
                self._step("override_limits", guard="idle")
            ]
        if action in ("override.feed", "override.rapid", "override.spindle", "velocity.max"):
            self._guard("ready")
            limits = {
                "override.feed": ("feedrate", "feedOverride", 0, config.feed_max),
                "override.rapid": ("rapidrate", "rapidOverride", 0, 1),
                "override.spindle": (
                    "spindleoverride",
                    "spindleOverride",
                    config.spindle_override_min,
                    config.spindle_override_max,
                ),
                "velocity.max": ("maxvel", "maxVelocity", 0, config.max_velocity),
            }
            method, key, minimum, maximum = limits[action]
            self._require(maximum is not None and maximum >= 0, "INI 没有速度上限")
            value = self._number(
                payload.get("value"),
                "倍率" if action.startswith("override.") else "最大速度",
                minimum,
                maximum,
            )
            return [
                self._step(
                    method,
                    value,
                    guard="ready",
                    expected=lambda: math.isclose(
                        self._snapshot[key], value, rel_tol=1e-6, abs_tol=1e-9
                    ),
                )
            ]
        if action in ("file.open", "file.save"):
            self._require(not s["busy"] and not self._jogs, "运行时不能更换程序")
            path = payload.get("path")
            self._require(
                isinstance(path, str) and os.path.isabs(path) and "\x00" not in path,
                "程序路径必须为绝对路径",
            )
            self._require(len(path.encode("utf-8")) <= 254, "程序路径过长")
            path = confined_path(path)
            self._require(
                not os.path.realpath(path).endswith("/3dlist/01 Orbit 50/Orbit50-XYZBC.gcode"),
                "请从模型库的 Orbit 50 专用入口确认演示",
            )
            if action == "file.save":
                atomic_write(path, payload.get("text"))
            self._require(os.path.isfile(path), "程序文件不存在")
            return [
                self._step(
                    "program_open",
                    path,
                    expected=lambda: (
                        os.path.realpath(self._snapshot["file"]) == os.path.realpath(path)
                    ),
                )
            ]
        if action in ("tool.reload", "tooltable.save"):
            self._require(not s["busy"] and not self._jogs, "运行时不能重载刀具表")
            if action == "tooltable.save":
                text = payload.get("text")
                self._require(isinstance(text, str), "刀具表必须为文本")
                path = s["toolTablePath"]
                self._require(bool(path), "实际 INI 没有配置刀具表路径")
                path = confined_path(path, machine_data=True)
                tool_table(text)
                atomic_write(path, text)
            return [self._step("load_tool_table")]
        raise ValueError("尚不支持的控制动作：" + action)

    def _program_units(self, value, axis):
        if axis in "ABC":
            self._require(self._snapshot["angularUnits"] > 0, "未知角度单位")
            return value / self._snapshot["angularUnits"]
        codes = self._snapshot["activeCodes"]
        self._require("G20" in codes or "G21" in codes, "未知 G20/G21 程序单位")
        # linear_units is native units per millimetre; payload is native units.
        return value / self._snapshot["linearUnits"] / (25.4 if "G20" in codes else 1)

    def _mdi_steps(self, text):
        self._guard("homedIdle")
        self._require(isinstance(text, str) and bool(text.strip()), "MDI 命令为空")
        text = text.strip()
        self._require(
            not any(char in text for char in "\x00\r\n") and len(text.encode("utf-8")) <= 254,
            "MDI 必须为单行且不超过 254 字节",
        )
        return self._mode_steps("mdi", "homedIdle") + [self._step("mdi", text, guard="homedIdle")]

    def stop_jog(self):
        """Cancel unsent starts and stop every jog owned by this controller."""
        if self._orbit_active():
            self._steps.clear()
        had_pending = bool(
            self._steps and self._action in ("jog.start", "machine.jog-plus", "machine.jog-minus")
        )
        if had_pending:
            self._steps.clear()
        jogs = sorted(self._jogs)
        self._refresh(False)
        if not self._snapshot["connected"]:
            if jogs or had_pending:
                self._result("unknown", "连接不可用，无法确认点动已停止")
            return
        if jogs:
            self._steps = deque(
                self._step("jog", self._constant("JOG_STOP"), mode, index) for mode, index in jogs
            )
            self._action = "jog.stop"
            self._advance()
        elif had_pending:
            self._result("completed", "尚未发送的点动已取消")
        self._publish()

    def close(self):
        if self._closed:
            return
        if self._cam_job and self._cam_job["state"] in ACTIVE:
            self._update_cam(self._cam_job, "unknown", "控制服务会话关闭；不重放加工")
        self.stop_jog()
        # Stops are sent once; close never starts or replays another operation.
        self._steps.clear()
        self._closed = True
        if self._hal_feedback is not None:
            self._hal_feedback.close()
        self._stat = self._command = self._error_channel = None
        self._snapshot = offline("控制器已关闭")
        self._publish()

    def _capabilities(self):
        s = self._snapshot
        connected = s["connected"] and not self._closed
        ready = connected and s["powered"] and not s["estop"]
        idle = ready and not s["busy"] and not self._jogs
        free = not self._steps
        homed_idle = idle and self._homed()
        home_all_ready = bool(self._config and self._config.can_home_all())
        home_ready = bool(
            self._config
            and any(self._config.can_home([joint]) for joint in range(self._config.joints))
        )
        can_power_home = (
            connected
            and free
            and not s["busy"]
            and not self._jogs
            and (
                (not s["estop"] and (s["powered"] or s["taskState"] in ("off", "estop-reset")))
                or (s["estop"] and not s["powered"] and s["taskState"] == "estop")
            )
            and home_all_ready
            and not (self._config.orbit_fixture and _orbit.tool_reason(s))
            and not (self._config.z_first and (s["estop"] or not self._switches_clear()))
            and not s["limitOverride"]
            and s["spindleDirection"] == 0
            and not (self._cam_job and self._cam_job["state"] in ACTIVE)
        )
        caps = {
            "machine.estop": connected,
            "machine.debug": connected and free and not s["busy"] and not self._jogs,
            "machine.power": connected and (s["powered"] or not s["estop"]),
            "program.stop": connected,
            "jog.stop": connected,
            "spindle.stop": connected,
            "machine.power-and-home": can_power_home,
            "program.run-homed": homed_idle
            and free
            and self._config.z_first
            and bool(self._config.manual_axes)
            and bool(s["file"])
            and not s["limitOverride"]
            and not s["blockDelete"]
            and self._switches_clear(),
            "program.home-and-run": can_power_home
            and not s["estop"]
            and bool(s["file"])
            and len(self._config.home_all_joints) == self._config.joints
            and not s["blockDelete"],
            "program.run": homed_idle and bool(s["file"]) and free,
            "program.run-line": homed_idle and bool(s["file"]) and free,
            "program.step": ready and bool(s["file"]) and (homed_idle or s["paused"]) and free,
            "program.pause": ready
            and s["mode"] == "auto"
            and s["busy"]
            and not s["paused"]
            and free,
            "program.resume": ready and s["mode"] == "auto" and s["paused"] and free,
            "program.optional": connected and free,
            "program.block-delete": self._can_set_block_delete(),
            "machine.mode": idle and free,
            "motion.mode": idle and free,
            "mode.joint": idle and free,
            "mode.world": homed_idle and free,
            "machine.home-all": idle
            and free
            and home_all_ready
            and (not self._config.z_first or can_power_home),
            "machine.unhome-all": idle and free,
            "home": idle and free and home_ready,
            "unhome": idle and free,
            "machine.home": idle and free and home_ready,
            "machine.unhome": idle and free,
            "mdi.execute": homed_idle and free,
            "mdi.go": homed_idle and free,
            "machine.touch-off": homed_idle and free,
            "machine.zero-selected": homed_idle and free,
            "tool.touch-off": homed_idle and bool(s["tool"]) and free,
            "tool.reload": connected and not s["busy"] and not self._jogs and free,
            "file.open": connected and not s["busy"] and not self._jogs and free,
            "coolant.flood": ready and free,
            "coolant.mist": ready and free,
            "override.feed": ready and free,
            "override.rapid": ready and free,
            "override.spindle": ready and free,
            "velocity.max": ready and free,
            "spindle.forward": idle and free,
            "spindle.reverse": idle and free,
            "spindle.cw": idle and free,
            "spindle.ccw": idle and free,
            "spindle.increase": idle and bool(s["spindleDirection"]) and free,
            "spindle.decrease": idle and bool(s["spindleDirection"]) and free,
            "spindle.brake": idle and not s["spindleDirection"] and free,
            "machine.override-limits": idle
            and not self._config.z_first
            and free
            and bool(
                self._stat
                and any(
                    j.get("min_hard_limit", False) or j.get("max_hard_limit", False)
                    for j in self._stat.joint[: self._stat.joints]
                )
            ),
        }
        for axis in AXES:
            mapped = bool(self._config and self._config.joint_map.get(axis))
            eligible = bool(mapped and self._config.can_home(self._config.joint_map[axis]))
            caps["machine.home-" + axis] = idle and free and axis in s["axes"] and eligible
            caps["machine.unhome-" + axis] = idle and free and axis in s["axes"] and mapped
        for system in (*SYSTEMS, "G92"):
            caps["machine.zero-" + system] = homed_idle and free
        caps["file.save"] = caps["file.open"]
        caps["tooltable.save"] = caps["tool.reload"] and bool(s["toolTablePath"])
        manual = bool(self._manual_pending)
        if manual:
            safety = ("machine.estop", "machine.power", "program.stop", "spindle.stop", "jog.stop")
            for name in caps:
                if name not in safety:
                    caps[name] = False
        manual_ready = idle and free and self._manual_context() and not any(s["homed"][3:])
        caps["machine.manual-home-confirm"] = manual_ready
        caps["machine.manual-home-cancel"] = manual and idle and free
        caps["jog.start"] = (
            manual_ready
            if manual
            else idle
            and free
            and (s["motionMode"] == "joint" or self._homed())
            and (not self._config.z_first or home_all_ready)
        )
        caps["machine.jog-plus"] = caps["machine.jog-minus"] = caps["jog.start"] and not manual
        if self._config and self._config.commissioning_jog:
            for name in caps:
                if name not in (
                    "machine.estop",
                    "machine.power",
                    "program.stop",
                    "spindle.stop",
                    "jog.stop",
                ):
                    caps[name] = False
            clear = connected and self._jog_setup_clear()
            caps["machine.power"] = caps["machine.power"] and (s["powered"] or clear)
            caps["jog.start"] = idle and free and clear
        if self._limit:
            for key in caps:
                if key not in ("machine.estop", "jog.stop", "program.stop", "spindle.stop"):
                    caps[key] = False
            caps["machine.power"] = connected and s["powered"]
            fault = self._limit_info()
            caps["program.resume"] = bool(fault and fault["canResume"])
        return caps


# END: Controller
# --------#
