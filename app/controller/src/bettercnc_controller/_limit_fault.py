"""Hard-limit observations and single-incident recovery policy. Never override a switch."""

from uuid import uuid4

from ._config import AXES


def contacts(stat, config):
    result = []
    for index, joint in enumerate(stat.joint[: stat.joints]):
        labels = [axis for axis, indices in config.joint_map.items() if index in indices]
        axis = labels[0] if len(labels) == 1 else f"J{index}"
        for key, sign in (("min_hard_limit", "-"), ("max_hard_limit", "+")):
            if not joint.get(key):
                continue
            # Only the shared home switch on the joint currently homing is expected.
            if config.z_first and joint.get("homing") and axis + sign in ("X-", "Y-", "Z+"):
                continue
            result.append(axis + sign)
    return result


def program(s):
    return s["mode"] == "auto" and (s["busy"] or s["paused"]) and bool(s["file"])


def identity(s, stat):
    return (
        s["file"],
        s["currentLine"],
        s["tool"],
        s["actualPosition"],
        s["commandedPosition"],
        s["g5xOffset"],
        s["g92Offset"],
        s["toolOffset"],
        s["rotationXY"],
        stat.echo_serial_number,
    )


# --------#
# BEGIN: LimitFault
class LimitFault:
    """A fault can only lose permissions as feedback arrives."""

    def __init__(self, pins, previous, s, stat, config, jog):
        self.id = uuid4().hex
        self.pins = pins
        self.active = True
        self.context = "program" if program(previous) or program(s) else "jog" if jog else "idle"
        self.original = identity(s, stat)
        self.trusted = bool(
            previous["connected"]
            and previous["powered"]
            and all(previous["homed"])
            and not previous["estop"]
            and not previous["limitOverride"]
            and len(pins) == 1
            and config.z_first
            and config.can_home_all()
            and config.get("BETTERCNC_HOMING", "RUNTIME_MODE") == "READY"
            and all(
                config.get("BETTERCNC_HOMING", key) == "YES"
                for key in ("DRIVE_WIRING_AND_SCALE_VERIFIED", "SAFETY_CHAIN_VERIFIED")
            )
        )
        self.plan = None
        self.acknowledged = False
        self.recovering = False
        if self.context == "program":
            self.trusted &= bool(program(previous) and previous["file"] == s["file"])
        elif self.context == "jog" and pins == [jog] and jog[0] in "XYZ":
            axis = jog[0]
            prefix = "Z" if axis == "Z" else "XY"
            distance = config.number("BETTERCNC_HOMING", prefix + "_RETREAT_MM")
            speed = config.number("BETTERCNC_HOMING", prefix + "_RETREAT_MM_S")
            if (distance, speed) == ((10, 5) if axis == "Z" else (20, 10)):
                self.plan = dict(
                    axis=axis, direction=-1 if jog[1] == "+" else 1, distance=distance, speed=speed
                )

    def observe(self, pins, s, stat, module):
        self.active = bool(pins)
        if (
            not s["powered"]
            or s["estop"]
            or not all(s["homed"])
            or s["limitOverride"]
            or stat.state == module.RCS_ERROR
            or identity(s, stat)[:-1] != self.original[:-1]
            or (self.context == "program" and stat.echo_serial_number != self.original[-1])
            or any(j.get("fault") or j.get("homing") for j in stat.joint[: stat.joints])
        ):
            self.trusted = False
        if self.context == "program":
            if not (
                program(s)
                and s["paused"]
                and stat.interp_state == module.INTERP_PAUSED
                and stat.inpos
                and s["velocity"] == 0
            ):
                self.trusted = False
        elif s["mode"] != "manual" or s["spindleDirection"] or s["linearUnits"] != 1:
            self.trusted = False

    def retreat(self, s, config):
        if (
            not self.trusted
            or self.active
            or not self.plan
            or s["busy"]
            or s["motionMode"] != "world"
            or s["velocity"] != 0
        ):
            return False
        axis = self.plan["axis"]
        index = AXES.index(axis)
        limits = config.axis_limits[axis]
        speed = self.plan["speed"]
        start = s["actualPosition"][index]
        end = start + self.plan["direction"] * self.plan["distance"]
        return (
            config.joint_map.get(axis) == [index]
            and speed <= min(config.joint_limits[index] or 0, limits["maxVelocity"] or 0)
            and limits["min"] <= min(start, end) <= max(start, end) <= limits["max"]
            and s["commandedPosition"][index] == start
        )

    def snapshot(self, s, config, free):
        ready = free and self.trusted and not self.active and not self.acknowledged
        return dict(
            id=self.id,
            contacts=self.pins,
            context=self.context,
            active=self.active,
            acknowledged=self.acknowledged,
            plan=self.plan,
            recovering=self.recovering,
            canResume=ready and self.context == "program",
            canRetreat=ready and self.retreat(s, config),
        )


# END: LimitFault
# --------#
