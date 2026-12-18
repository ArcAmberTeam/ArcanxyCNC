"""Bounded exhibition moves. No user file, offsets, MDI, homing or spindle commands."""

import math
from dataclasses import dataclass

from ._config import AXES, ORBIT_FIXTURE

ACTION = "program.orbit-demo"
SPEED = {0: 5.0, 1: 5.0, 2: 2.5, 4: 3.0, 5: 3.6}
DISPLAY_XYZ = (180, 125, -15)
# World coordinates in degrees. Trivkins BC maps to world indices 4 and 5.
# Keep each native increment bounded even if communication is interrupted.
MAX_INCREMENT = 15
POSITIONS = ((30, -90), (70, -180), (40, -270), (65, -360), (0, -360))
ANGLE_TOL = 0.01
PARK_TOL = 0.005


def speed(index, fixture):
    return SPEED[index] if fixture else 3.0


def verified_park(payload, fixture):
    if fixture and payload.pop("fixture", None) != ORBIT_FIXTURE:
        raise ValueError("请在本机确认 Orbit 50 假刀演示路径")
    point = payload.get("parkedXYZ")
    if (
        set(payload) != {"clearanceConfirmed", "parkedXYZ"}
        or payload["clearanceConfirmed"] is not True
        or not isinstance(point, list)
        or len(point) != 3
        or not all(type(v) in (int, float) and math.isfinite(v) for v in point)
    ):
        raise ValueError("请现场确认工装、主轴隔离、XYZ 位置及完整摆动空间")
    return tuple(point)


def tool_reason(s):
    if s["tool"] != 0:
        return "演示要求刀具号为零，禁止安装真刀"
    if (
        s["spindleSpeed"] != 0
        or s["spindleDirection"] != 0
        or s.get("spindleFeedbackRpm") not in (None, 0)
        or s["mist"]
        or s["flood"]
    ):
        return "演示要求主轴和冷却已停止"
    return ""


def reason(s, config, stat, module):
    if not s["connected"] or not config:
        return "未连接控制器"
    if (
        not config.z_first
        or config.manual_axes != "BC"
        or not config.can_home_all()
        or config.get("BETTERCNC_HOMING", "RUNTIME_MODE") != "READY"
        or any(
            config.get("BETTERCNC_HOMING", field) != "YES"
            for field in ("SAFETY_CHAIN_VERIFIED", "DRIVE_WIRING_AND_SCALE_VERIFIED")
        )
        or not config.axis_limits["C"].get("wrappedRotary")
        or s["axes"] != list("XYZBC")
        or s["linearUnits"] != 1
        or s["angularUnits"] != 1
        or any(
            min(
                config.axis_limits[axis]["maxVelocity"] or 0,
                config.joint_limits[j] or 0,
                config.jog_targets.get(axis, 0),
            )
            < speed(AXES.index(axis), config.orbit_fixture)
            for j, axis in enumerate("XYZBC")
            if config.orbit_fixture or j >= 3
        )
    ):
        return "请检查五轴验收、连续 C 轴和各轴速度上限"
    if not s["powered"] or s["estop"] or s["homed"] != [True] * 5:
        return "仅允许已使能且五轴全部已回零的机床演示"
    if s["mode"] != "manual" or stat.motion_mode != module.TRAJ_MODE_TELEOP:
        return "请在手动模式使用世界坐标"
    for key in ("actualPosition", "commandedPosition"):
        for axis, value in zip("XYZ", s[key][:3], strict=True):
            limit = config.axis_limits[axis]
            if not limit["min"] <= value <= limit["max"]:
                return "XYZ 停放位置超出机床范围"
    issue = tool_reason(s)
    if issue:
        return issue
    if (
        s["paused"]
        or s["blockDelete"]
        or s["limitOverride"]
        or stat.interp_state != module.INTERP_IDLE
        or stat.queue
        or stat.active_queue
        or any(
            j.get("homing")
            or j.get("min_soft_limit")
            or j.get("max_soft_limit")
            or not j.get("enabled")
            for j in stat.joint[:5]
        )
    ):
        return "请检查程序、限位和轴报警"
    return ""


@dataclass
class Segment:
    start: tuple
    end: tuple
    index: int
    fixture: bool
    locked: tuple | None = None

    def check(self, s, moving):
        # Lock both readings independently. Only the currently requested axis may change.
        readings = tuple(tuple(s[key][:3]) for key in ("commandedPosition", "actualPosition"))
        if self.locked is None:
            self.locked = readings
        for key, locked in zip(("commandedPosition", "actualPosition"), self.locked, strict=True):
            pos = s[key]
            for axis in SPEED:
                a = self.start[axis]
                b = self.end[axis] if moving else a
                tol = PARK_TOL if axis < 3 else ANGLE_TOL
                if axis < 3 and (axis != self.index or not moving) and pos[axis] != locked[axis]:
                    return "XYZ 停放位置变化，已取消后续转位"
                if not min(a, b) - tol <= pos[axis] <= max(a, b) + tol:
                    return "机床位置偏离演示路径，已取消后续动作"
        return ""

    def finished(self, s):
        return (
            not s["busy"]
            and s["velocity"] == 0
            and all(
                abs(s[key][i] - self.end[i]) <= (PARK_TOL if i < 3 else ANGLE_TOL)
                for key in ("actualPosition", "commandedPosition")
                for i in SPEED
            )
        )


def segments(park, s, fixture):
    if tuple(s["actualPosition"][:3]) != park or any(
        not math.isclose(a, b, abs_tol=PARK_TOL, rel_tol=0)
        for a, b in zip(park, s["commandedPosition"][:3], strict=True)
    ):
        raise ValueError("请重新核对 XYZ 机床坐标")
    position = [*park, 0, 0, 0]
    # XYZ use the fresh machine origin. No diagonal travel or descent before both arrivals.
    goals = list(enumerate(DISPLAY_XYZ)) if fixture else []
    for b, c in POSITIONS:
        goals.extend(((5, c), (4, b)))
    for index, target in goals:
        while position[index] != target:
            start = tuple(position)
            remaining = target - position[index]
            if abs(remaining) <= MAX_INCREMENT + PARK_TOL:
                position[index] = target
            else:
                position[index] += math.copysign(MAX_INCREMENT, remaining)
            yield Segment(start, tuple(position), index, fixture)
