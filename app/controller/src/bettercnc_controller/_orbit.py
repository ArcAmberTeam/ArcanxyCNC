"""Fixed empty-table indexing. No user file, offsets, MDI, homing or spindle commands."""

import math
from dataclasses import dataclass

ACTION = "program.orbit-demo"
SPEED = 3.0
# World coordinates in degrees. Trivkins BC maps to world indices 4 and 5.
# Keep each native increment bounded even if communication is interrupted.
MAX_INCREMENT = 15
POSITIONS = ((30, -90), (70, -180), (40, -270), (65, -360), (0, -360))
ANGLE_TOL = 0.01
PARK_TOL = 0.005


def verified_park(payload):
    point = payload.get("parkedXYZ")
    if (
        set(payload) != {"clearanceConfirmed", "parkedXYZ"}
        or payload["clearanceConfirmed"] is not True
        or not isinstance(point, list)
        or len(point) != 3
        or not all(type(v) in (int, float) and math.isfinite(v) for v in point)
    ):
        raise ValueError("请现场确认空台、主轴隔离、XYZ 停放位置及完整摆动空间")
    return tuple(point)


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
            < SPEED
            for j, axis in enumerate("BC", 3)
        )
    ):
        return "需要已验收的 XYZBC 连续 C 轴配置，B/C 允许速度至少 3°/s"
    if not s["powered"] or s["estop"] or s["homed"] != [True] * 5:
        return "仅允许已使能且五轴全部已回零的机床演示"
    if s["mode"] != "manual" or stat.motion_mode != module.TRAJ_MODE_TELEOP:
        return "请在手动模式使用世界坐标"
    for key in ("actualPosition", "commandedPosition"):
        for axis, value in zip("XYZ", s[key][:3], strict=True):
            limit = config.axis_limits[axis]
            if not limit["min"] <= value <= limit["max"]:
                return "XYZ 停放位置超出机床范围"
    if s["tool"] != 0:
        return "演示要求空主轴且刀具号为零"
    if (
        s["spindleSpeed"] != 0
        or s["spindleDirection"] != 0
        or s.get("spindleFeedbackRpm") not in (None, 0)
        or s["mist"]
        or s["flood"]
    ):
        return "演示要求主轴和冷却已停止"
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


@dataclass(frozen=True)
class Segment:
    park: tuple
    commanded_park: tuple
    start: tuple
    end: tuple
    index: int

    def check(self, s, moving):
        lo, hi = (self.start, self.end) if moving else (self.start, self.start)
        for key, locked in (
            ("commandedPosition", self.commanded_park),
            ("actualPosition", self.park),
        ):
            pos = s[key]
            if tuple(pos[:3]) != locked:
                return "XYZ 停放位置变化，已取消后续转位"
            for axis, a, b in zip((4, 5), lo, hi, strict=True):
                if not min(a, b) - ANGLE_TOL <= pos[axis] <= max(a, b) + ANGLE_TOL:
                    return "B/C 未在预期位置，请检查起点和转台状态"
        return ""

    def finished(self, s):
        return (
            not s["busy"]
            and s["velocity"] == 0
            and all(
                abs(s[key][i] - goal) <= ANGLE_TOL
                for key in ("actualPosition", "commandedPosition")
                for i, goal in enumerate(self.end, 4)
            )
        )


def segments(park, commanded):
    # Allow initial step quantization, then lock both independent readings exactly.
    if any(
        not math.isclose(a, b, abs_tol=PARK_TOL, rel_tol=0)
        for a, b in zip(park, commanded, strict=True)
    ):
        raise ValueError("XYZ 指令位置与反馈位置不一致")
    bc = [0, 0]
    for goal in POSITIONS:
        for i in (1, 0):
            while bc[i] != goal[i]:
                old = tuple(bc)
                bc[i] += max(-MAX_INCREMENT, min(MAX_INCREMENT, goal[i] - bc[i]))
                yield Segment(park, commanded, old, tuple(bc), 4 + i)
