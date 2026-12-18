"""Read configuration through the LinuxCNC INI API, including #INCLUDE support."""

import math
import os
import re

AXES = "XYZABCUVW"
SYSTEMS = ("G54", "G55", "G56", "G57", "G58", "G59", "G59.1", "G59.2", "G59.3")
ORBIT_FIXTURE = "plastic-x180-y125-z-15-v1"
Z_FIRST_REVISION = "zhulong-z-first-v1"
BC_HOMING_REVISION = "bc-xyz-parallel-homing-20261124"


class Configuration:
    def __init__(self, module, path):
        self.path = os.path.realpath(os.path.expanduser(path)) if path else None
        self.ini = module.ini(self.path) if self.path else None
        self.no_force_homing = self.get("TRAJ", "NO_FORCE_HOMING") == "1"
        self.joints = int(self.number("KINS", "JOINTS", 0))
        self.joint_map = {}
        kinematics = self.get("KINS", "KINEMATICS") or ""
        self.kinematics_model = next(iter(kinematics.split()), None)
        # Only trivkins defines a known Cartesian-to-joint mapping. A Cartesian
        # axis name is never used as a guessed joint index for other kinematics.
        if kinematics.split()[:1] == ["trivkins"]:
            match = re.search(r"(?:^|\s)coordinates=([XYZABCUVWxyzabcuvw]+)(?:\s|$)", kinematics)
            # This is trivkins' documented default, not TRAJ COORDINATES order.
            coordinates = match.group(1).upper() if match else AXES
            if 0 < self.joints <= len(coordinates):
                for joint, axis in enumerate(coordinates[: self.joints]):
                    self.joint_map.setdefault(axis, []).append(joint)
        self.max_velocity = self.number("TRAJ", "MAX_LINEAR_VELOCITY")
        self.jog_max_velocity = self.number("DISPLAY", "MAX_LINEAR_VELOCITY", self.max_velocity)
        self.feed_max = self.number("DISPLAY", "MAX_FEED_OVERRIDE", 1.0)
        self.spindle_override_min = self.number("DISPLAY", "MIN_SPINDLE_OVERRIDE", 0.0)
        self.spindle_override_max = self.number("DISPLAY", "MAX_SPINDLE_OVERRIDE", 1.0)
        self.spindle_min = self.number("SPINDLE_0", "MIN_FORWARD_VELOCITY", 0.0)
        self.spindle_max = self.number("SPINDLE_0", "MAX_FORWARD_VELOCITY")
        self.spindle_min = self.number(
            "DISPLAY",
            "MIN_SPINDLE_SPEED",
            self.number("DISPLAY", "MIN_SPINDLE_0_SPEED", self.spindle_min),
        )
        self.spindle_max = self.number(
            "DISPLAY",
            "MAX_SPINDLE_SPEED",
            self.number("DISPLAY", "MAX_SPINDLE_0_SPEED", self.spindle_max),
        )
        self.default_spindle = self.number(
            "DISPLAY", "DEFAULT_SPINDLE_SPEED", self.number("DISPLAY", "DEFAULT_SPINDLE_0_SPEED")
        )
        self.axis_limits = {}
        self.joint_limits = {}
        self.home_sequences = {}
        for axis in AXES:
            section = "AXIS_" + axis
            self.axis_limits[axis] = {
                "min": self.number(section, "MIN_LIMIT"),
                "max": self.number(section, "MAX_LIMIT"),
                "maxVelocity": self.number(section, "MAX_VELOCITY"),
            }
            if axis == "C" and self.get(section, "WRAPPED_ROTARY") == "1":
                self.axis_limits[axis]["wrappedRotary"] = True
        for joint in range(self.joints):
            section = "JOINT_" + str(joint)
            self.joint_limits[joint] = self.number(section, "MAX_VELOCITY")
            sequence = self.number(section, "HOME_SEQUENCE")
            if sequence is not None and not sequence.is_integer():
                raise ValueError(f"INI [{section}] HOME_SEQUENCE must be an integer")
            self.home_sequences[joint] = int(sequence) if sequence is not None else None
        # Native homing omits unspecified sequences (default 1000) and positive
        # values above 100. Negative values select synchronized groups; do not
        # silently reinterpret an invalid negative sequence as an excluded joint.
        self.home_all_joints = [
            joint
            for joint, sequence in self.home_sequences.items()
            if sequence is not None and sequence <= 100
        ]
        sequences = sorted({abs(self.home_sequences[joint]) for joint in self.home_all_joints})
        self.home_all_valid = (
            bool(sequences)
            and sequences[0] in (0, 1)
            and sequences == list(range(sequences[0], sequences[0] + len(sequences)))
        )
        section = "BETTERCNC_HOMING"
        self.manual_axes = self.get(section, "MANUAL_HOMING") or ""
        self.z_first = self.get(section, "CONFIGURATION_REVISION") == Z_FIRST_REVISION
        self.orbit_fixture = self.z_first and self.get(section, "ORBIT_50_FIXTURE") == ORBIT_FIXTURE
        self.commissioning_jog = self.get(section, "RUNTIME_MODE") == "JOG"
        self.jog_targets = {}
        if self.z_first:
            for axis in "XYZ":
                target = self.number("BETTERCNC_JOG", "Z_MM_S" if axis == "Z" else "XY_MM_S")
                if target is not None:
                    if not 0 < target <= (5 if axis == "Z" else 15):
                        raise ValueError("点动目标超出范围")
                    self.jog_targets[axis] = target
            for axis in "BC":
                target = self.number("BETTERCNC_JOG", axis + "_DEG_S")
                if target is not None:
                    if not 0 < target <= 5:
                        raise ValueError("旋转轴点动目标超出范围")
                    self.jog_targets[axis] = target
        if self.commissioning_jog and not self._valid_jog_profile():
            raise ValueError("低速点动配置未通过安全校验")
        self.dedicated_homing = (
            self.z_first
            or bool(self.manual_axes)
            or self.get("EMCMOT", "HOMEMOD") == "zhulong_homing"
            or self.get("BETTERCNC_HOMING", "PROFILE") == "zhulong-v2"
            or os.environ.get("BETTERCNC_KIOSK") == "1"
        )
        self.homing_message = self._homing_policy() if self.dedicated_homing else ""
        # A BC search across the full 600 mm X envelope takes 300 s at 2 mm/s,
        # before the double-touch retreats and settling time.
        self.homing_timeout = (
            900
            if self.get("BETTERCNC_HOMING", "CONFIGURATION_REVISION") == BC_HOMING_REVISION
            else 300
        )

    def _valid_jog_profile(self):
        section = "BETTERCNC_HOMING"
        return (
            self.z_first
            and not self.no_force_homing
            and self.get(section, "PROFILE") == "zhulong-v2"
            and self.get("EMCMOT", "HOMEMOD") == "zhulong_homing"
            and self.get("TRAJ", "COORDINATES") == "XYZBC"
            and self.get("TRAJ", "LINEAR_UNITS") == "mm"
            and self.get("TRAJ", "ANGULAR_UNITS") == "degree"
            and self.joints == 5
            and self.manual_axes == "BC"
            and self.joint_map == {axis: [i] for i, axis in enumerate("XYZBC")}
            and all(
                self.get(section, key + "_VERIFIED") == "YES"
                for key in ("SAFETY_CHAIN", "SWITCH_INPUTS", "DRIVE_WIRING_AND_SCALE")
            )
            and all(
                self.get(section, key + "_VERIFIED") == "NO"
                for key in ("MOTOR_MAPPING", "MOTOR_DIRECTIONS", "HOMING_SPEEDS")
            )
            and all(
                0 < (self.joint_limits[i] or 0) <= 0.5
                and self.number(f"JOINT_{i}", "STEP_SCALE")
                and self.get(f"JOINT_{i}", "TYPE") == ("LINEAR" if i < 3 else "ANGULAR")
                for i in range(5)
            )
        )

    def _homing_policy(self):
        """Validate the effective, package-prepared INI; never infer measured travel."""
        if self.commissioning_jog:
            return "低速点动调试中，需验收电机映射、方向、距离和回零速度"
        section = "BETTERCNC_HOMING"
        if (
            self.get(section, "PROFILE") != "zhulong-v2"
            or self.get("EMCMOT", "HOMEMOD") != "zhulong_homing"
        ):
            return "回零未配置：尚未启用已验证的烛龙 XYZ 回零配置"
        if self.no_force_homing:
            return "回零未配置：专用机禁止 NO_FORCE_HOMING 绕过回零"
        if (self.get("TRAJ", "LINEAR_UNITS") or "").lower() != "mm":
            return "回零未配置：烛龙回零配置要求毫米机床单位"
        if (self.get(section, "SWITCH_INPUTS_VERIFIED") or "").upper() != "YES":
            return "回零未配置：必须确认三轴开关输入与极性"
        if (self.get(section, "MOTOR_MAPPING_VERIFIED") or "").upper() != "YES":
            return "回零未配置：XYZ 电机通道与实机轴尚未核验；开关验证不能代替电机验证"
        if (self.get(section, "MOTOR_DIRECTIONS_VERIFIED") or "").upper() != "YES":
            return "回零未配置：电机方向尚未核验，请先逐轴点动确认方向"
        if self.home_all_joints != [0, 1, 2] or any(
            self.joint_map.get(axis) != [joint] for joint, axis in enumerate("XYZ")
        ):
            return "回零未配置：XYZ joint 映射或 HOME ALL 集合不匹配"
        revision = self.get(section, "CONFIGURATION_REVISION")
        if self.z_first:
            return self._z_first_policy()
        if self.manual_axes:
            return "回零未配置：手动轴需要匹配的分段回零方案"
        parallel = revision == "zhulong-xyz-v5-20261026"
        bc = revision == BC_HOMING_REVISION
        commissioned = parallel or bc or revision == "zhulong-xyz-20261026"
        if bc and self.get(section, "TRAVEL_SOURCE") != "OPERATOR_CONFIRMED_ENVELOPE":
            return "回零未配置：BC 三轴可用行程尚未确认"
        if parallel and (
            self.get(section, "PARALLEL_TEST_CONDITION") != "EMPTY_TABLE_NO_TOOL"
            or self.number(section, "SWITCH_OVERRUN_MM") != 1
        ):
            return "回零未配置：并行回零缺少空台测试条件或开关余量记录"
        for joint, axis, direction in (
            (0, "X", -1),
            (1, "Y", -1 if commissioned else 1),
            (2, "Z", -1),
        ):
            travel = self.number(section, f"TRAVEL_{axis}_MM")
            if travel is None or travel <= 15:
                return f"回零未配置：{axis} 轴缺少大于 15 mm 的已确认可用总行程"
            joint_section = "JOINT_" + str(joint)
            expected_scale = -320 if joint == 2 else 320
            if bc and self.number(joint_section, "STEP_SCALE") != expected_scale:
                return f"回零未配置：{axis} 轴脉冲当量或方向已改变，需要重新核验"
            sequence = 1 if parallel or bc else joint + 1
            search = self.number(joint_section, "HOME_SEARCH_VEL")
            latch = self.number(joint_section, "HOME_LATCH_VEL")
            final = self.number(joint_section, "HOME_FINAL_VEL")
            if (
                search is None
                or latch is None
                or final is None
                or not 0
                < direction * latch
                < direction * search
                <= (15 if parallel and axis != "Z" else 5)
                or not 0 < final <= 5
                or self.number(joint_section, "HOME") != 0
                or self.number(joint_section, "HOME_OFFSET") != direction * 5
                or self.home_sequences[joint] != sequence
                or (self.get(joint_section, "HOME_IGNORE_LIMITS") or "").upper() != "YES"
                or (self.get(joint_section, "HOME_USE_INDEX") or "").upper() != "NO"
            ):
                return f"回零未配置：{axis} 轴搜索、定位或退开参数不符合已验证配置"
            if parallel or bc:
                acceleration = self.number(joint_section, "MAX_ACCELERATION")
                backoff = self.number(joint_section, "HOME_BACKOFF_VEL")
                # Keep a 0.5 mm braking budget including 10 ms detection/control
                # allowance. This checks the configured deceleration only,
                # not proof of the actual motor deceleration or machine latency.
                if (
                    acceleration is None
                    or acceleration <= 0
                    or backoff is None
                    or not 0 < backoff <= 2
                    or abs(latch) > 1
                    or (axis == "Z" and final > 2)
                    or search * search / (2 * acceleration) + abs(search) * 0.010 > 0.5
                ):
                    return f"回零未配置：{axis} 轴速度、减速预算或慢退速度不符合开关余量"
            lower, upper = (-travel + 10, 0) if direction > 0 else (0, travel - 10)
            if parallel or bc:
                lower = -0.1
            for limits in ("AXIS_" + axis, joint_section):
                minimum = self.number(limits, "MIN_LIMIT")
                maximum = self.number(limits, "MAX_LIMIT")
                if (
                    minimum is None
                    or maximum is None
                    or not lower <= minimum <= 0 <= maximum <= upper
                    or minimum >= maximum
                    or ((parallel or bc) and minimum != -0.1)
                ):
                    return f"回零未配置：{axis} 轴软限位未落在已确认行程内"
        return ""

    def _z_first_policy(self):
        section = "BETTERCNC_HOMING"
        layout = "XYZ" + self.manual_axes
        if self.get(section, "ORBIT_50_FIXTURE") is not None and (
            not self.orbit_fixture
            or layout != "XYZBC"
            or not self.axis_limits["C"].get("wrappedRotary")
            or self.get(section, "RUNTIME_MODE") != "READY"
            or self.get(section, "SAFETY_CHAIN_VERIFIED") != "YES"
            or self.get(section, "DRIVE_WIRING_AND_SCALE_VERIFIED") != "YES"
        ):
            return "回零未配置：请核实 Orbit 50 假刀工装与整机验收"
        if (
            layout not in ("XYZ", "XYZC", "XYZBC")
            or self.joints != len(layout)
            or self.joint_map != {axis: [i] for i, axis in enumerate(layout)}
            or self.get("TRAJ", "COORDINATES") != layout
            or self.get("TRAJ", "ANGULAR_UNITS") not in ("deg", "degree")
            or self.get(section, "TRAVEL_SOURCE") != "SWITCH_TO_SWITCH"
            or self.get(section, "HOMING_SPEEDS_VERIFIED") != "YES"
        ):
            return "回零未配置：请核验轴顺序、开关间距和寻零速度"
        for joint, axis in enumerate(layout):
            key = f"JOINT_{joint}"
            rotary = joint >= 3
            coord = f"AXIS_{axis}"
            wrapped = self.get(coord, "WRAPPED_ROTARY")
            if (
                wrapped not in (None, "0", "1")
                or self.get(key, "WRAPPED_ROTARY") is not None
                or (wrapped == "1" and (layout != "XYZBC" or axis != "C"))
            ):
                return f"回零未配置：{axis} 轴连续旋转配置无效"
            if (
                self.get(key, "TYPE") != ("ANGULAR" if rotary else "LINEAR")
                or not self.number(key, "STEP_SCALE")
                or self.number(key, "HOME") != 0
                or self.get(key, "HOME_USE_INDEX") != "NO"
                or self.get(key, "HOME_ABSOLUTE_ENCODER") not in (None, "0")
                or self.get(key, "HOME_IS_SHARED") not in (None, "NO")
                or self.get(key, "HOME_NO_REHOME") not in (None, "NO")
                or self.get(key, "LOCKING_INDEXER") not in (None, "NO")
                or (self.joint_limits[joint] or 0) <= 0
            ):
                return f"回零未配置：{axis} 轴类型、比例或回零参数无效"
            if rotary:
                if (
                    self.home_sequences[joint] != 101
                    or self.number(key, "HOME_SEARCH_VEL") != 0
                    or self.number(key, "HOME_LATCH_VEL") != 0
                    or self.number(key, "HOME_OFFSET") != 0
                    or self.get(key, "HOME_IGNORE_LIMITS") not in (None, "NO")
                ):
                    return f"回零未配置：{axis} 轴必须排除自动搜索并在当前位置置零"
                if wrapped == "1":
                    if self.get(coord, "TYPE") != "ANGULAR" or any(
                        self.get(target, field) is not None
                        for target in (key, coord)
                        for field in (
                            "MIN_LIMIT",
                            "MAX_LIMIT",
                            "MEASURED_TRAVEL_DEG",
                            "ESTIMATED_TRAVEL",
                        )
                    ):
                        return "回零未配置：连续旋转的 C 轴须为角度轴且不设行程或上下限"
                    continue
                if self.number(coord, "MEASURED_TRAVEL_DEG") != 180:
                    return f"回零未配置：{axis} 轴总行程应为 180°"
                limits = (-90, 90)
            else:
                travel = self.number(section, f"TRAVEL_{axis}_MM")
                z = axis == "Z"
                sign = 1 if z else -1
                speed = sign * (self.number(key, "HOME_SEARCH_VEL") or 0)
                accel = self.number(key, "MAX_ACCELERATION") or 0
                if (
                    not travel
                    or travel <= 15
                    or self.home_sequences[joint] != (1 if z else 2)
                    or self.number(key, "HOME_OFFSET") != sign * 5
                    or self.number(key, "HOME_LATCH_VEL") != sign * 0.5
                    or self.number(key, "HOME_BACKOFF_VEL") != 2
                    or self.number(key, "HOME_FINAL_VEL") != 2
                    or self.get(key, "HOME_IGNORE_LIMITS") != "YES"
                    or not 0.5 < speed <= (10 if self.orbit_fixture else 5 if z else 15)
                    or max(speed, 2) > self.joint_limits[joint]
                    or accel <= 0
                    or speed**2 / (2 * accel) + speed * 0.010 > 0.5
                ):
                    return f"回零未配置：{axis} 轴行程、速度、顺序或退开量不符"
                limits = (10 - travel, 0) if z else (0, travel - 10)
                if self.orbit_fixture:
                    maximum = self.joint_limits[joint]
                    pairs = ((3.5, 5), (10, 10)) if z else ((10, 15),)
                    if (
                        (speed, maximum) not in pairs
                        or accel != 500
                        or travel != (210, 250, 50)[joint]
                        or self.axis_limits[axis]["maxVelocity"] != maximum
                        or self.number(coord, "MAX_ACCELERATION") != 500
                    ):
                        return "回零未配置：Orbit 50 寻零速度、加速度或行程不符"
            for target in (key, "AXIS_" + axis):
                low = self.number(target, "MIN_LIMIT")
                high = self.number(target, "MAX_LIMIT")
                if (
                    low is None
                    or high is None
                    or not limits[0] <= low <= 0 <= high <= limits[1]
                    or high - low <= 5
                    or ((rotary or self.orbit_fixture) and (low, high) != limits)
                ):
                    return f"回零未配置：{axis} 轴软限位与行程不符"
        if self.orbit_fixture:
            # Each signed search speed was checked against the matched fixture above.
            return ""
        xy = self.number("JOINT_0", "HOME_SEARCH_VEL")
        if xy != self.number("JOINT_1", "HOME_SEARCH_VEL") or -xy <= self.number(
            "JOINT_2", "HOME_SEARCH_VEL"
        ):
            return "回零未配置：XY 寻零速度应相同且高于 Z"
        return ""

    def can_home(self, joints):
        if not joints or (self.z_first and joints != [0, 1, 2]):
            return False
        if self.dedicated_homing:
            return not self.homing_message and all(joint in (0, 1, 2) for joint in joints)
        return True

    def can_home_all(self):
        return self.home_all_valid and self.can_home(self.home_all_joints)

    def get(self, section, key):
        return self.ini.find(section, key) if self.ini else None

    def number(self, section, key, default=None):
        value = self.get(section, key)
        if value is None:
            return default
        result = float(value)
        if not math.isfinite(result):
            raise ValueError(f"INI [{section}] {key} must be finite")
        return result

    def file(self, section, key):
        value = self.get(section, key)
        if not value:
            return None
        value = os.path.expanduser(os.path.expandvars(value))
        if not os.path.isabs(value):
            value = os.path.join(os.path.dirname(self.path), value)
        return os.path.realpath(value)

    def snapshot(self):
        return {
            "iniPath": self.path,
            "kinematicsModel": self.kinematics_model,
            "parameterFile": self.file("RS274NGC", "PARAMETER_FILE"),
            "toolTablePath": self.file("EMCIO", "TOOL_TABLE"),
            "programPrefix": self.file("DISPLAY", "PROGRAM_PREFIX"),
            "pyvcpPath": self.file("DISPLAY", "PYVCP"),
            "defaultSpindleSpeed": self.default_spindle,
            "spindleMin": self.spindle_min,
            "spindleMax": self.spindle_max,
            "maxVelocityLimit": self.max_velocity,
            "jogMaxVelocity": self.jog_max_velocity,
            "jogTargets": self.jog_targets,
            "commissioningJog": self.commissioning_jog,
            "jointMap": self.joint_map,
            "axisLimits": self.axis_limits,
            "noForceHoming": self.no_force_homing,
            "homeAllJoints": list(self.home_all_joints),
            "homingConfigured": self.can_home_all(),
            "homingMessage": self.homing_message,
            "randomToolChanger": self.get("EMCIO", "RANDOM_TOOLCHANGER") == "1",
            "feedOverrideMax": self.feed_max,
            "spindleOverrideMin": self.spindle_override_min,
            "spindleOverrideMax": self.spindle_override_max,
        }
