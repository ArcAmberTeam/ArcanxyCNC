"""HOME ALL completion and dedicated-machine interlocks via the public API."""

import os
import unittest
from pathlib import Path
from unittest.mock import patch

from test_controller import FakeClock, FakeLinuxCNC

from bettercnc_controller import Controller


def six_joint_vendor():
    vendor = FakeLinuxCNC()
    vendor.ini_values[("KINS", "JOINTS")] = "6"
    vendor.ini_values[("KINS", "KINEMATICS")] = "trivkins coordinates=XYZABC"
    vendor.status.joints = 6
    vendor.status.axis_mask = 63
    vendor.status.homed = [0] * 6
    vendor.status.joint = [dict(vendor.status.joint[0]) for _ in range(6)]
    for joint in range(3):
        vendor.ini_values[(f"JOINT_{joint}", "HOME_SEQUENCE")] = str(joint + 1)
    for joint in range(3, 6):
        vendor.ini_values[(f"JOINT_{joint}", "HOME_SEQUENCE")] = "101"
    return vendor


def verified_profile(vendor):
    """Only a test fixture: these distances are never production commissioning data."""
    vendor.ini_values[("EMCMOT", "HOMEMOD")] = "zhulong_homing"
    vendor.ini_values[("TRAJ", "LINEAR_UNITS")] = "mm"
    vendor.ini_values[("BETTERCNC_HOMING", "PROFILE")] = "zhulong-v2"
    vendor.ini_values[("BETTERCNC_HOMING", "SWITCH_INPUTS_VERIFIED")] = "YES"
    vendor.ini_values[("BETTERCNC_HOMING", "MOTOR_MAPPING_VERIFIED")] = "YES"
    vendor.ini_values[("BETTERCNC_HOMING", "MOTOR_DIRECTIONS_VERIFIED")] = "YES"
    for joint, axis, direction in ((0, "X", -1), (1, "Y", 1), (2, "Z", -1)):
        vendor.ini_values[("BETTERCNC_HOMING", f"TRAVEL_{axis}_MM")] = "100"
        values = {
            "HOME": "0",
            "HOME_OFFSET": str(direction * 5),
            "HOME_SEARCH_VEL": str(direction * 2),
            "HOME_LATCH_VEL": str(direction * 0.5),
            "HOME_FINAL_VEL": "2",
            "HOME_IGNORE_LIMITS": "YES",
            "HOME_USE_INDEX": "NO",
        }
        for key, value in values.items():
            vendor.ini_values[(f"JOINT_{joint}", key)] = value
        for section in ("AXIS_" + axis, f"JOINT_{joint}"):
            vendor.ini_values[(section, "MIN_LIMIT")] = "-90" if direction > 0 else "0"
            vendor.ini_values[(section, "MAX_LIMIT")] = "0" if direction > 0 else "90"


def parallel_profile():
    vendor = FakeLinuxCNC()
    verified_profile(vendor)
    vendor.status.homed = [0, 0, 0]
    vendor.ini_values.update(
        {
            ("KINS", "KINEMATICS"): "trivkins coordinates=XYZ",
            ("BETTERCNC_HOMING", "CONFIGURATION_REVISION"): "zhulong-xyz-v5-20261026",
            ("BETTERCNC_HOMING", "PARALLEL_TEST_CONDITION"): "EMPTY_TABLE_NO_TOOL",
            ("BETTERCNC_HOMING", "SWITCH_OVERRUN_MM"): "1",
        }
    )
    for joint, axis, travel in ((0, "X", 420), (1, "Y", 275), (2, "Z", 90)):
        vendor.ini_values[("BETTERCNC_HOMING", f"TRAVEL_{axis}_MM")] = str(travel)
        for key, value in {
            "HOME_OFFSET": "-5",
            "HOME_SEARCH_VEL": "-5" if axis == "Z" else "-15",
            "HOME_BACKOFF_VEL": "2",
            "HOME_LATCH_VEL": "-1",
            "HOME_FINAL_VEL": "2" if axis == "Z" else "5",
            "HOME_SEQUENCE": "1",
            "MAX_ACCELERATION": "750",
        }.items():
            vendor.ini_values[(f"JOINT_{joint}", key)] = value
        for section in (f"JOINT_{joint}", f"AXIS_{axis}"):
            vendor.ini_values[(section, "MIN_LIMIT")] = "-0.1"
            vendor.ini_values[(section, "MAX_LIMIT")] = str(travel - 10)
    return vendor


def bc_profile():
    vendor = parallel_profile()
    vendor.ini_values.update(
        {
            ("BETTERCNC_HOMING", "CONFIGURATION_REVISION"): "bc-xyz-parallel-homing-20261124",
            ("BETTERCNC_HOMING", "TRAVEL_SOURCE"): "OPERATOR_CONFIRMED_ENVELOPE",
        }
    )
    for joint, axis, travel, maximum in (
        (0, "X", 600, 580),
        (1, "Y", 400, 380),
        (2, "Z", 90, 50),
    ):
        vendor.ini_values[("BETTERCNC_HOMING", f"TRAVEL_{axis}_MM")] = str(travel)
        for key, value in {
            "STEP_SCALE": "-320" if axis == "Z" else "320",
            "HOME_SEARCH_VEL": "-2",
            "HOME_LATCH_VEL": "-0.5",
            "HOME_BACKOFF_VEL": "1",
            "HOME_FINAL_VEL": "2",
            "HOME_SEQUENCE": "1",
            "MAX_ACCELERATION": "50",
        }.items():
            vendor.ini_values[(f"JOINT_{joint}", key)] = value
        for section in (f"JOINT_{joint}", f"AXIS_{axis}"):
            vendor.ini_values[(section, "MAX_LIMIT")] = str(maximum)
    return vendor


class HomingPolicyTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {"BETTERCNC_KIOSK": "0"})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_confirmed_manual_home_waits_for_power_and_only_homes_configured_joints(self):
        vendor = six_joint_vendor()
        vendor.status.enabled = False
        vendor.status.task_state = vendor.STATE_OFF
        vendor.status.file = ""
        controller = Controller(module=vendor)
        action = "machine.power-and-home"
        self.assertTrue(controller.poll()["capabilities"][action])
        for clearance in (None, False, 1, "true"):
            self.assertFalse(controller.dispatch(action, {"clearanceConfirmed": clearance}))
        self.assertEqual(vendor.calls, [])
        self.assertTrue(controller.dispatch(action, {"clearanceConfirmed": True}))
        self.assertFalse(controller.poll()["capabilities"][action])
        self.assertEqual(vendor.calls, [("state", (vendor.STATE_ON,))])
        vendor.confirm(apply=False)
        controller.poll()
        self.assertEqual(len(vendor.calls), 1)
        for method in ("mode", "teleop_enable", "home"):
            vendor.confirm()
            controller.poll()
            self.assertEqual(vendor.calls[-1][0], method)
        self.assertEqual(vendor.calls[-1][1], (-1,))
        vendor.confirm(apply=False)
        vendor.status.homed[:3] = [1, 1, 1]
        self.assertEqual(controller.poll()["commandState"], "completed")
        self.assertEqual(len(vendor.calls), 4)

    def test_manual_home_obeys_estop_before_and_after_enabling(self):
        vendor = FakeLinuxCNC()
        vendor.status.enabled = False
        vendor.status.task_state = vendor.STATE_OFF
        vendor.status.estop = True
        controller = Controller(module=vendor)
        action = "machine.power-and-home"
        confirmed = {"clearanceConfirmed": True}
        self.assertFalse(controller.poll()["capabilities"][action])
        self.assertFalse(controller.dispatch(action, confirmed))
        self.assertEqual(vendor.calls, [])
        vendor.status.estop = False
        self.assertTrue(controller.dispatch(action, confirmed))
        vendor.confirm()
        vendor.status.estop = True
        self.assertEqual(controller.poll()["commandState"], "error")
        self.assertEqual(vendor.calls, [("state", (vendor.STATE_ON,))])

    def test_confirmed_manual_home_waits_for_estop_reset_before_power_and_home(self):
        vendor = bc_profile()
        vendor.status.estop = True
        vendor.status.enabled = False
        vendor.status.task_state = vendor.STATE_ESTOP
        controller = Controller(module=vendor)
        action = "machine.power-and-home"
        self.assertTrue(controller.poll()["capabilities"][action])
        self.assertFalse(controller.poll()["capabilities"]["program.home-and-run"])
        self.assertFalse(controller.dispatch(action, {"clearanceConfirmed": False}))
        self.assertEqual(vendor.calls, [])
        self.assertTrue(controller.dispatch(action, {"clearanceConfirmed": True}))
        self.assertEqual(vendor.calls, [("state", (vendor.STATE_ESTOP_RESET,))])
        vendor.confirm(apply=False)
        controller.poll()
        self.assertEqual(len(vendor.calls), 1)
        vendor.confirm()
        controller.poll()
        self.assertEqual(vendor.calls[-1], ("state", (vendor.STATE_ON,)))
        for method in ("mode", "teleop_enable", "home"):
            vendor.confirm()
            controller.poll()
            self.assertEqual(vendor.calls[-1][0], method)
        self.assertEqual(vendor.calls[-1], ("home", (-1,)))
        vendor.confirm()
        self.assertEqual(controller.poll()["commandState"], "completed")

    def test_unreleased_estop_cannot_advance_to_enable_or_home(self):
        vendor = bc_profile()
        vendor.status.estop = True
        vendor.status.enabled = False
        vendor.status.task_state = vendor.STATE_ESTOP
        clock = FakeClock()
        controller = Controller(module=vendor, clock=clock)
        self.assertTrue(controller.dispatch("machine.power-and-home", {"clearanceConfirmed": True}))
        vendor.confirm(apply=False)
        clock.now = 11
        self.assertEqual(controller.poll()["commandState"], "unknown")
        self.assertEqual(vendor.calls, [("state", (vendor.STATE_ESTOP_RESET,))])

    def test_bc_homing_preserves_acceptance_direction_sequence_and_braking_checks(self):
        controller = Controller(module=bc_profile())
        self.assertTrue(controller.poll()["capabilities"]["machine.home-all"])
        for key, value in (
            (("BETTERCNC_HOMING", "MOTOR_DIRECTIONS_VERIFIED"), "NO"),
            (("BETTERCNC_HOMING", "MOTOR_MAPPING_VERIFIED"), "NO"),
            (("BETTERCNC_HOMING", "TRAVEL_SOURCE"), "UNCONFIRMED"),
            (("BETTERCNC_HOMING", "TRAVEL_Z_MM"), "20"),
            (("JOINT_2", "STEP_SCALE"), "320"),
            (("JOINT_1", "HOME_SEARCH_VEL"), "2"),
            (("JOINT_2", "HOME_SEQUENCE"), "2"),
            (("JOINT_2", "HOME_OFFSET"), "5"),
            (("JOINT_2", "HOME_BACKOFF_VEL"), "0"),
            (("JOINT_0", "MAX_ACCELERATION"), "1"),
        ):
            with self.subTest(key=key, value=value):
                vendor = bc_profile()
                vendor.ini_values[key] = value
                controller = Controller(module=vendor)
                self.assertFalse(controller.poll()["capabilities"]["machine.home-all"])
                self.assertFalse(controller.dispatch("machine.home-all"))
                self.assertEqual(vendor.calls, [])

    def test_parallel_bc_homing_has_a_bounded_longer_completion_window(self):
        for action in ("machine.home-all", "machine.power-and-home"):
            with self.subTest(action=action):
                vendor = bc_profile()
                clock = FakeClock()
                controller = Controller(module=vendor, clock=clock)
                self.assertTrue(controller.dispatch(action, {"clearanceConfirmed": True}))
                vendor.confirm(apply=False)
                vendor.status.joint[2]["homing"] = True
                vendor.status.inpos = False
                clock.now = 600
                self.assertEqual(controller.poll()["commandState"], "sent")
                clock.now = 901
                self.assertEqual(controller.poll()["commandState"], "unknown")
                self.assertEqual(vendor.calls, [("home", (-1,))])

    def test_home_all_finishes_when_only_configured_xyz_finish(self):
        vendor = six_joint_vendor()
        controller = Controller(module=vendor)
        self.assertTrue(controller.dispatch("machine.home-all"))
        self.assertEqual(vendor.calls, [("home", (-1,))])
        vendor.confirm(apply=False)
        vendor.status.homed = [1, 1, 0, 0, 0, 0]
        self.assertEqual(controller.poll()["commandState"], "sent")
        vendor.status.homed[2] = 1
        vendor.status.joint[2]["homing"] = True
        self.assertEqual(controller.poll()["commandState"], "sent")
        vendor.status.joint[2]["homing"] = False
        snapshot = controller.poll()
        self.assertEqual(snapshot["commandState"], "completed")
        self.assertEqual(snapshot["homeAllJoints"], [0, 1, 2])
        self.assertTrue(snapshot["homeAllHomed"])
        self.assertEqual(snapshot["homed"], [True, True, True, False, False, False])

    def test_omitted_sequences_and_synchronized_groups_match_native_home_all(self):
        vendor = six_joint_vendor()
        for joint in range(3, 6):
            del vendor.ini_values[(f"JOINT_{joint}", "HOME_SEQUENCE")]
        vendor.ini_values[("JOINT_0", "HOME_SEQUENCE")] = "-1"
        vendor.ini_values[("JOINT_1", "HOME_SEQUENCE")] = "1"
        vendor.ini_values[("JOINT_2", "HOME_SEQUENCE")] = "2"
        controller = Controller(module=vendor)
        self.assertFalse(controller.dispatch("machine.home-X"))
        self.assertTrue(controller.dispatch("machine.home-all"))
        vendor.confirm(apply=False)
        vendor.status.homed[:3] = [1, 1, 1]
        self.assertEqual(controller.poll()["commandState"], "completed")

    def test_empty_or_gapped_home_all_is_rejected_before_native_commands(self):
        for sequences in ((101, 101, 101), (1, 3, 4), (-101, 1, 2)):
            with self.subTest(sequences=sequences):
                vendor = FakeLinuxCNC()
                for joint, sequence in enumerate(sequences):
                    vendor.ini_values[(f"JOINT_{joint}", "HOME_SEQUENCE")] = str(sequence)
                controller = Controller(module=vendor)
                self.assertFalse(controller.dispatch("machine.home-all"))
                self.assertFalse(controller.snapshot["capabilities"]["machine.home-all"])
                self.assertEqual(vendor.calls, [])

    def test_xyz_completion_does_not_authorize_any_coordinated_motion(self):
        vendor = six_joint_vendor()
        verified_profile(vendor)
        vendor.status.homed = [1, 1, 1, 0, 0, 0]
        controller = Controller(module=vendor)
        for action, payload in (
            ("mdi.execute", {"text": "G0 A1"}),
            ("mdi.execute", {"text": "G0 X1"}),
            ("machine.mode", {"mode": "mdi"}),
            ("program.run", {}),
            ("mode.world", {}),
        ):
            with self.subTest(action=action):
                self.assertFalse(controller.dispatch(action, payload))
        vendor.status.motion_mode = vendor.TRAJ_MODE_TELEOP
        self.assertFalse(
            controller.dispatch(
                "jog.start", {"axis": "X", "mode": "world", "direction": 1, "velocity": 1}
            )
        )
        snapshot = controller.poll()
        self.assertTrue(snapshot["homeAllHomed"])
        for name in ("mdi.execute", "program.run", "mode.world", "jog.start"):
            self.assertFalse(snapshot["capabilities"][name])
        self.assertEqual(vendor.calls, [])

    def test_dedicated_home_requires_verified_measurements_and_effective_parameters(self):
        cases = (
            (("BETTERCNC_HOMING", "TRAVEL_X_MM"), None),
            (("BETTERCNC_HOMING", "TRAVEL_Y_MM"), "5"),
            (("BETTERCNC_HOMING", "TRAVEL_Z_MM"), "15"),
            (("BETTERCNC_HOMING", "SWITCH_INPUTS_VERIFIED"), "NO"),
            (("BETTERCNC_HOMING", "MOTOR_MAPPING_VERIFIED"), None),
            (("BETTERCNC_HOMING", "MOTOR_MAPPING_VERIFIED"), "NO"),
            (("BETTERCNC_HOMING", "MOTOR_DIRECTIONS_VERIFIED"), None),
            (("BETTERCNC_HOMING", "MOTOR_DIRECTIONS_VERIFIED"), "NO"),
            (("EMCMOT", "HOMEMOD"), "homemod"),
            (("TRAJ", "LINEAR_UNITS"), "inch"),
            (("JOINT_0", "HOME_OFFSET"), "0"),
            (("JOINT_1", "HOME_SEARCH_VEL"), "-2"),
            (("JOINT_2", "HOME_LATCH_VEL"), "0"),
            (("JOINT_0", "MAX_LIMIT"), "100"),
            (("JOINT_3", "HOME_SEQUENCE"), "4"),
        )
        for setting, value in cases:
            with self.subTest(setting=setting, value=value):
                vendor = six_joint_vendor()
                verified_profile(vendor)
                if value is None:
                    del vendor.ini_values[setting]
                else:
                    vendor.ini_values[setting] = value
                controller = Controller(module=vendor)
                self.assertFalse(controller.dispatch("machine.home-all"))
                self.assertFalse(controller.dispatch("machine.home-X"))
                self.assertFalse(controller.dispatch("home", {"joint": 0}))
                self.assertIn("回零未配置", controller.snapshot["commandMessage"])
                self.assertFalse(controller.snapshot["capabilities"]["machine.home-all"])
                self.assertEqual(vendor.calls, [])

    def test_verified_dedicated_profile_homes_xyz_but_never_immediate_homes_abc(self):
        vendor = six_joint_vendor()
        verified_profile(vendor)
        controller = Controller(module=vendor)
        self.assertFalse(controller.dispatch("machine.home-A"))
        self.assertFalse(controller.dispatch("home", {"joint": 4}))
        self.assertEqual(vendor.calls, [])
        self.assertTrue(controller.dispatch("machine.home-X"))
        self.assertEqual(vendor.calls, [("home", (0,))])
        self.assertFalse(controller.snapshot["capabilities"]["machine.home-A"])

    def test_commissioned_profile_enables_home_all_with_negative_xyz_search(self):
        vendor = FakeLinuxCNC()
        vendor.status.homed = [0, 0, 0]
        verified_profile(vendor)
        vendor.ini_values[("BETTERCNC_HOMING", "CONFIGURATION_REVISION")] = "zhulong-xyz-20261026"
        for joint in range(3):
            vendor.ini_values[(f"JOINT_{joint}", "HOME_SEQUENCE")] = str(joint + 1)
        for key, value in (
            ("HOME_SEARCH_VEL", "-2"),
            ("HOME_LATCH_VEL", "-0.5"),
            ("HOME_OFFSET", "-5"),
        ):
            vendor.ini_values[("JOINT_1", key)] = value
        for section in ("AXIS_Y", "JOINT_1"):
            vendor.ini_values[(section, "MIN_LIMIT")] = "0"
            vendor.ini_values[(section, "MAX_LIMIT")] = "90"
        controller = Controller(module=vendor)
        self.assertTrue(controller.poll()["capabilities"]["machine.home-all"])
        self.assertFalse(controller.dispatch("program.run"))
        self.assertTrue(controller.dispatch("machine.home-all"))
        self.assertEqual(vendor.calls, [("home", (-1,))])

    def test_parallel_home_waits_for_all_axes_then_allows_coordinated_motion(self):
        for profile in (parallel_profile, bc_profile):
            with self.subTest(profile=profile.__name__):
                vendor = profile()
                controller = Controller(module=vendor)
                self.assertTrue(controller.poll()["capabilities"]["machine.home-all"])
                self.assertFalse(controller.dispatch("program.run"))
                self.assertTrue(controller.dispatch("machine.home-all"))
                self.assertEqual(vendor.calls, [("home", (-1,))])
                vendor.confirm(apply=False)
                vendor.status.homed = [1, 1, 0]
                self.assertEqual(controller.poll()["commandState"], "sent")
                vendor.status.homed[2] = 1
                vendor.status.joint[2]["homing"] = True
                self.assertEqual(controller.poll()["commandState"], "sent")
                vendor.status.joint[2]["homing"] = False
                snapshot = controller.poll()
                self.assertEqual(snapshot["commandState"], "completed")
                for name in ("mode.world", "mdi.execute", "program.run"):
                    self.assertTrue(snapshot["capabilities"][name], name)

    def test_parallel_home_rejects_unreviewed_speed_clearance_and_braking_budget(self):
        for setting, value in (
            (("BETTERCNC_HOMING", "PARALLEL_TEST_CONDITION"), "UNKNOWN"),
            (("BETTERCNC_HOMING", "SWITCH_OVERRUN_MM"), "0.5"),
            (("JOINT_0", "HOME_SEARCH_VEL"), "-16"),
            (("JOINT_2", "HOME_SEARCH_VEL"), "-15"),
            (("JOINT_0", "HOME_BACKOFF_VEL"), "15"),
            (("JOINT_0", "HOME_LATCH_VEL"), "-10"),
            (("JOINT_2", "HOME_FINAL_VEL"), "5"),
            (("JOINT_1", "HOME_BACKOFF_VEL"), "0"),
            (("JOINT_0", "MAX_ACCELERATION"), "100"),
            (("JOINT_1", "HOME_SEQUENCE"), "2"),
            (("JOINT_0", "MIN_LIMIT"), "0"),
            (("AXIS_Z", "MIN_LIMIT"), "-5"),
        ):
            with self.subTest(setting=setting, value=value):
                vendor = parallel_profile()
                vendor.ini_values[setting] = value
                controller = Controller(module=vendor)
                self.assertFalse(controller.dispatch("machine.home-all"))
                self.assertFalse(controller.poll()["capabilities"]["machine.home-all"])
                self.assertEqual(vendor.calls, [])

    def test_unverified_motor_mapping_blocks_homing_and_coordinated_motion(self):
        vendor = FakeLinuxCNC()
        verified_profile(vendor)
        del vendor.ini_values[("BETTERCNC_HOMING", "MOTOR_MAPPING_VERIFIED")]
        controller = Controller(module=vendor)
        for action, payload in (
            ("machine.home-all", {}),
            ("home", {"joint": 0}),
            ("mdi.execute", {"text": "G0 X1"}),
            ("program.run", {}),
        ):
            self.assertFalse(controller.dispatch(action, payload))
        self.assertIn("电机通道", controller.snapshot["homeAllUnavailableReason"])
        self.assertEqual(vendor.calls, [])

    def test_home_all_reason_tracks_estop_power_and_pending_commands(self):
        vendor = FakeLinuxCNC()
        controller = Controller(module=vendor)
        self.assertEqual(controller.poll()["homeAllUnavailableReason"], "")
        vendor.status.estop = True
        self.assertIn("急停", controller.poll()["homeAllUnavailableReason"])
        vendor.status.estop = False
        vendor.status.enabled = False
        self.assertIn("未使能", controller.poll()["homeAllUnavailableReason"])
        vendor.status.enabled = True
        self.assertTrue(controller.dispatch("machine.home-all"))
        self.assertIn("等待命令", controller.snapshot["homeAllUnavailableReason"])
        self.assertEqual(vendor.calls, [("home", (-1,))])

    def test_actual_three_axis_profile_authorizes_motion_only_after_xyz_are_homed(self):
        vendor = FakeLinuxCNC()
        verified_profile(vendor)
        vendor.ini_values[("KINS", "KINEMATICS")] = "trivkins coordinates=XYZ"
        for joint in range(3):
            vendor.ini_values[(f"JOINT_{joint}", "HOME_SEQUENCE")] = str(joint + 1)
        vendor.status.homed = [0, 0, 0]
        controller = Controller(module=vendor)
        self.assertTrue(controller.dispatch("machine.home-all"))
        vendor.confirm(apply=False)
        vendor.status.homed = [1, 1, 1]
        snapshot = controller.poll()
        self.assertEqual(snapshot["commandState"], "completed")
        self.assertTrue(snapshot["capabilities"]["mdi.execute"])
        self.assertTrue(snapshot["capabilities"]["program.run"])
        self.assertTrue(snapshot["capabilities"]["mode.world"])
        self.assertEqual(snapshot["homed"], [True, True, True])

    def test_kiosk_legacy_instant_homing_and_no_force_bypass_are_blocked(self):
        with patch.dict(os.environ, {"BETTERCNC_KIOSK": "1"}):
            vendor = FakeLinuxCNC()
            vendor.ini_values[("TRAJ", "NO_FORCE_HOMING")] = "1"
            vendor.status.homed = [0, 0, 0]
            controller = Controller(module=vendor)
            self.assertFalse(controller.dispatch("machine.home-all"))
            self.assertFalse(controller.dispatch("mdi.execute", {"text": "G0 X1"}))
            self.assertEqual(vendor.calls, [])
        vendor = FakeLinuxCNC()
        controller = Controller(module=vendor)
        self.assertTrue(controller.dispatch("machine.home-all"))
        self.assertEqual(vendor.calls, [("home", (-1,))])

    def test_unhome_all_still_waits_for_every_joint(self):
        vendor = six_joint_vendor()
        verified_profile(vendor)
        vendor.status.homed = [1] * 6
        controller = Controller(module=vendor)
        self.assertTrue(controller.dispatch("machine.unhome-all"))
        vendor.confirm(apply=False)
        vendor.status.homed[:3] = [0, 0, 0]
        self.assertEqual(controller.poll()["commandState"], "sent")
        vendor.status.homed[3:] = [0, 0, 0]
        self.assertEqual(controller.poll()["commandState"], "completed")


def z_first_profile():
    vendor = parallel_profile()
    status = vendor.status
    status.joints = 5
    status.axis_mask = 55
    status.homed = [1] * 5
    status.joint = [dict(status.joint[0]) for _ in range(5)]
    vendor.ini_values.update(
        {
            ("KINS", "JOINTS"): "5",
            ("KINS", "KINEMATICS"): "trivkins coordinates=XYZBC",
            ("TRAJ", "COORDINATES"): "XYZBC",
            ("TRAJ", "ANGULAR_UNITS"): "degree",
            ("BETTERCNC_HOMING", "CONFIGURATION_REVISION"): "zhulong-z-first-v1",
            ("BETTERCNC_HOMING", "TRAVEL_SOURCE"): "SWITCH_TO_SWITCH",
            ("BETTERCNC_HOMING", "MANUAL_HOMING"): "BC",
            ("BETTERCNC_HOMING", "HOMING_SPEEDS_VERIFIED"): "YES",
        }
    )
    for j, (axis, travel, low, high) in enumerate(
        [
            ("X", 210, 0, 200),
            ("Y", 250, 0, 240),
            ("Z", 50, -40, 0),
            ("B", 180, -90, 90),
            ("C", 180, -90, 90),
        ]
    ):
        joint = f"JOINT_{j}"
        section = f"AXIS_{axis}"
        if j < 3:
            vendor.ini_values["BETTERCNC_HOMING", f"TRAVEL_{axis}_MM"] = str(travel)
        else:
            vendor.ini_values[section, "MEASURED_TRAVEL_DEG"] = str(travel)
        for target in (joint, section):
            vendor.ini_values[target, "MIN_LIMIT"] = str(low)
            vendor.ini_values[target, "MAX_LIMIT"] = str(high)
            vendor.ini_values[target, "MAX_VELOCITY"] = "5" if j < 3 else "1"
        for key, value in {
            "TYPE": "LINEAR" if j < 3 else "ANGULAR",
            "STEP_SCALE": "100",
            "HOME": "0",
            "HOME_USE_INDEX": "NO",
            "HOME_SEARCH_VEL": ("-5", "-5", "2", "0", "0")[j],
            "HOME_LATCH_VEL": ("-0.5", "-0.5", "0.5", "0", "0")[j],
            "HOME_OFFSET": ("-5", "-5", "5", "0", "0")[j],
            "HOME_FINAL_VEL": "2",
            "HOME_SEQUENCE": ("2", "2", "1", "101", "101")[j],
        }.items():
            vendor.ini_values[joint, key] = value
    return vendor


# --------#
# BEGIN: LimitFaultTests
class LimitFaultTests(unittest.TestCase):
    def ready(self):
        vendor = z_first_profile()
        for key, value in {
            "RUNTIME_MODE": "READY",
            "SAFETY_CHAIN_VERIFIED": "YES",
            "DRIVE_WIRING_AND_SCALE_VERIFIED": "YES",
            "Z_RETREAT_MM": "10",
            "Z_RETREAT_MM_S": "5",
            "XY_RETREAT_MM": "20",
            "XY_RETREAT_MM_S": "10",
        }.items():
            vendor.ini_values["BETTERCNC_HOMING", key] = value
        vendor.ini_values["BETTERCNC_JOG", "XY_MM_S"] = "15"
        vendor.ini_values["BETTERCNC_JOG", "Z_MM_S"] = "5"
        return vendor, Controller(module=vendor)

    def test_rotary_feed_requires_homed_world_mode_and_keeps_joint_jog_slow(self):
        for joint, axis in [(3, "B"), (4, "C")]:
            vendor, controller = self.ready()
            vendor.ini_values["BETTERCNC_JOG", axis + "_DEG_S"] = "5"
            for key in (f"JOINT_{joint}", "AXIS_" + axis):
                vendor.ini_values[key, "MAX_VELOCITY"] = "5"
            self.assertEqual(controller.poll()["jogTargets"][axis], 5)
            payload = {"axis": axis, "direction": 1, "velocity": 5}
            self.assertFalse(controller.dispatch("jog.start", payload))
            self.assertFalse(controller.dispatch("jog.start", {**payload, "axis": joint}))
            vendor.status.motion_mode = vendor.TRAJ_MODE_TELEOP
            vendor.status.homed[joint] = 0
            self.assertFalse(controller.dispatch("jog.start", payload))
            vendor.status.homed[joint] = 1
            self.assertTrue(controller.dispatch("jog.start", payload))
            self.assertEqual(vendor.calls, [("jog", (vendor.JOG_CONTINUOUS, 0, joint + 1, 5))])

    def test_held_switch_on_startup_can_only_be_acknowledged(self):
        vendor, controller = self.ready()
        vendor.status.joint[1]["max_hard_limit"] = True
        status = controller.poll()
        self.assertEqual(status["jogTargets"], {"X": 15, "Y": 15, "Z": 5})
        fault = status["limitFault"]
        self.assertEqual(fault["contacts"], ["Y+"])
        self.assertEqual(fault["context"], "idle")
        self.assertFalse(fault["canRetreat"])
        self.assertFalse(controller.dispatch("machine.override-limits"))
        self.assertFalse(controller.dispatch("jog.start", {"limitId": fault["id"]}))
        self.assertTrue(controller.dispatch("limit.acknowledge", {"id": fault["id"]}))
        self.assertTrue(controller.poll()["limitFault"]["acknowledged"])
        self.assertFalse(controller.poll()["capabilities"]["jog.start"])
        vendor.status.joint[1]["max_hard_limit"] = False
        self.assertIsNone(controller.poll()["limitFault"])
        vendor.status.joint[1]["max_hard_limit"] = True
        self.assertFalse(controller.dispatch("limit.acknowledge", {"id": fault["id"]}))
        self.assertFalse(vendor.calls)

    def test_expected_homing_switch_is_not_a_fault(self):
        vendor, controller = self.ready()
        z = vendor.status.joint[2]
        z.update(homing=True, max_hard_limit=True)
        self.assertIsNone(controller.poll()["limitFault"])
        z["min_hard_limit"] = True
        self.assertEqual(controller.poll()["limitFault"]["contacts"], ["Z-"])
        z["homing"] = False
        fault = controller.poll()["limitFault"]
        self.assertEqual(fault["contacts"], ["Z-", "Z+"])
        self.assertFalse(fault["canRetreat"])

    def test_released_verified_single_switch_has_one_bounded_hold(self):
        for joint, axis, pos, speed, distance in [
            (0, "X", 80, 10, 20),
            (1, "Y", 80, 10, 20),
            (2, "Z", -8, 5, 10),
        ]:
            vendor, controller = self.ready()
            s = vendor.status
            s.motion_mode = vendor.TRAJ_MODE_TELEOP
            s.position[joint] = s.actual_position[joint] = pos
            for key in (f"JOINT_{joint}", f"AXIS_{axis}"):
                vendor.ini_values[key, "MAX_VELOCITY"] = str(speed)
            self.assertTrue(
                controller.dispatch("jog.start", {"axis": axis, "direction": 1, "velocity": 1})
            )
            vendor.confirm()
            controller.poll()
            s.joint[joint]["max_hard_limit"] = True
            fault = controller.poll()["limitFault"]
            self.assertEqual(fault["context"], "jog")
            self.assertFalse(fault["canRetreat"])
            controller.stop_jog()
            vendor.confirm()
            controller.poll()
            s.joint[joint]["max_hard_limit"] = False
            self.assertTrue(controller.poll()["limitFault"]["canRetreat"])
            payload = {"limitId": fault["id"]}
            self.assertFalse(controller.dispatch("jog.start", {**payload, "direction": 1}))
            self.assertTrue(controller.dispatch("jog.start", payload))
            self.assertEqual(
                vendor.calls[-1], ("jog", (vendor.JOG_INCREMENT, 0, joint, -speed, distance))
            )
            controller.stop_jog()
            self.assertEqual(vendor.calls[-1], ("jog", (vendor.JOG_STOP, 0, joint)))
            vendor.confirm()
            self.assertIsNone(controller.poll()["limitFault"])
            self.assertFalse(controller.dispatch("jog.start", payload))

    def test_original_paused_task_only_and_never_after_position_loss(self):
        for change in (
            "none",
            "file",
            "homed",
            "power",
            "position",
            "serial",
            "disconnect",
            "error",
        ):
            vendor, controller = self.ready()
            s = vendor.status
            s.task_mode = vendor.MODE_AUTO
            s.interp_state = vendor.INTERP_PAUSED
            s.paused = True
            controller.poll()
            s.joint[0]["min_hard_limit"] = True
            fault = controller.poll()["limitFault"]
            self.assertEqual(fault["context"], "program")
            self.assertFalse(fault["canResume"])
            if change == "file":
                s.file = "other.ngc"
            if change == "homed":
                s.homed[1] = 0
            if change == "power":
                s.enabled = False
            if change == "position":
                s.actual_position[0] += 1
            if change == "serial":
                s.echo_serial_number += 1
            if change == "disconnect":
                vendor.available = False
            if change == "error":
                vendor.errors.append((vendor.NML_ERROR, "fault"))
            controller.poll()
            vendor.available = True
            s.enabled = True
            s.homed[1] = 1
            s.joint[0]["min_hard_limit"] = False
            self.assertFalse(controller.dispatch("program.resume"))
            resumed = controller.dispatch("program.resume", {"limitId": fault["id"]})
            self.assertEqual(resumed, change == "none", change)
            if resumed:
                self.assertEqual(vendor.calls, [("auto", (vendor.AUTO_RESUME,))])
            else:
                self.assertTrue(controller.dispatch("program.stop"))
                self.assertEqual(vendor.calls, [("abort", ())])


# END: LimitFaultTests
# --------#


# --------#
# BEGIN: StagedHomingTests
class StagedHomingTests(unittest.TestCase):
    def test_jog_stage_only_permits_low_speed_joint_holds_without_homing(self):
        vendor = z_first_profile()
        vendor.status.homed = [0] * 5
        for i in range(5):
            vendor.ini_values[f"JOINT_{i}", "MAX_VELOCITY"] = "0.5"
        for key, value in {
            "RUNTIME_MODE": "JOG",
            "SAFETY_CHAIN_VERIFIED": "YES",
            "DRIVE_WIRING_AND_SCALE_VERIFIED": "YES",
            "MOTOR_MAPPING_VERIFIED": "NO",
            "MOTOR_DIRECTIONS_VERIFIED": "NO",
            "HOMING_SPEEDS_VERIFIED": "NO",
        }.items():
            vendor.ini_values["BETTERCNC_HOMING", key] = value
        controller = Controller(module=vendor)
        caps = controller.poll()["capabilities"]
        self.assertTrue(caps["jog.start"])
        for action in ("machine.power-and-home", "machine.home-all", "program.run", "mdi.execute"):
            self.assertFalse(caps[action])
            self.assertFalse(controller.dispatch(action, {"clearanceConfirmed": True}))
        jog = {"axis": "Z", "direction": 1, "velocity": 0.5, "joint": 2}
        for change in ({"velocity": 1}, {"increment": 1}, {"mode": "world"}, {"joint": 0}):
            self.assertFalse(controller.dispatch("jog.start", {**jog, **change}))
        vendor.status.joint[0]["min_hard_limit"] = True
        self.assertFalse(controller.dispatch("jog.start", jog))
        vendor.status.joint[0]["min_hard_limit"] = False
        self.assertTrue(controller.dispatch("jog.start", jog))
        self.assertEqual(vendor.calls[-1][1][1:], (1, 2, 0.5))
        controller.stop_jog()
        self.assertEqual(vendor.calls[-1][1][0], vendor.JOG_STOP)

    def pending(self, vendor=None):
        if vendor is None:
            vendor = z_first_profile()
        controller = Controller(module=vendor)
        self.assertTrue(controller.dispatch("machine.power-and-home", {"clearanceConfirmed": True}))
        self.assertEqual(vendor.calls, [("unhome", (-1,))])
        vendor.confirm()
        self.assertEqual(controller.poll()["manualHomingAxes"], [])
        self.assertEqual(vendor.calls[-1], ("home", (-1,)))
        vendor.confirm(apply=False)
        vendor.status.homed = [0, 0, 1, 0, 0]
        self.assertEqual(controller.poll()["manualHomingAxes"], [])
        vendor.status.homed = [1, 1, 1, 0, 0]
        vendor.status.joint[1]["homing"] = True
        self.assertEqual(controller.poll()["manualHomingAxes"], [])
        vendor.status.joint[1]["homing"] = False
        s = controller.poll()
        self.assertEqual(s["manualHomingAxes"], ["B", "C"])
        self.assertFalse(s["homeAllHomed"])
        self.assertFalse(s["capabilities"]["program.run"])
        self.assertFalse(s["capabilities"]["program.home-and-run"])
        return vendor, controller

    def wrapped_profile(self):
        vendor = z_first_profile()
        values = vendor.ini_values
        values["AXIS_C", "WRAPPED_ROTARY"] = "1"
        values["AXIS_C", "TYPE"] = "ANGULAR"
        del values["AXIS_C", "MEASURED_TRAVEL_DEG"]
        for section in ("AXIS_C", "JOINT_4"):
            for field in ("MIN_LIMIT", "MAX_LIMIT"):
                del values[section, field]
        return vendor

    def orbit_ready(self):
        vendor = self.wrapped_profile()
        s = vendor.status
        s.motion_mode = vendor.TRAJ_MODE_TELEOP
        s.tool_in_spindle = 0
        s.position[2] = s.actual_position[2] = -3.0
        for joint in s.joint:
            joint.update(enabled=True, fault=False, min_soft_limit=False, max_soft_limit=False)
        for field, value in (
            ("RUNTIME_MODE", "READY"),
            ("SAFETY_CHAIN_VERIFIED", "YES"),
            ("DRIVE_WIRING_AND_SCALE_VERIFIED", "YES"),
        ):
            vendor.ini_values["BETTERCNC_HOMING", field] = value
        for j, axis in enumerate("BC", 3):
            vendor.ini_values["BETTERCNC_JOG", axis + "_DEG_S"] = "5"
            for section in (f"JOINT_{j}", "AXIS_" + axis):
                vendor.ini_values[section, "MAX_VELOCITY"] = "5"
        payload = {"clearanceConfirmed": True, "parkedXYZ": [1, 2, -3]}
        return vendor, Controller(module=vendor), payload

    def fixture_vendor(self):
        vendor, _, payload = self.orbit_ready()
        vendor.status.motion_mode = vendor.TRAJ_MODE_FREE
        vendor.status.actual_position[:3] = vendor.status.position[:3] = [0.0] * 3
        payload.update(parkedXYZ=[0, 0, 0], fixture="plastic-x180-y125-z-15-v1")
        values = vendor.ini_values
        values["BETTERCNC_HOMING", "ORBIT_50_FIXTURE"] = payload["fixture"]
        values["BETTERCNC_JOG", "XY_MM_S"] = "15"
        values["BETTERCNC_JOG", "Z_MM_S"] = "5"
        for j, axis in enumerate("XYZ"):
            values[f"JOINT_{j}", "HOME_SEARCH_VEL"] = "10" if j == 2 else "-10"
            for section in (f"JOINT_{j}", "AXIS_" + axis):
                values[section, "MAX_ACCELERATION"] = "500"
                values[section, "MAX_VELOCITY"] = "10" if j == 2 else "15"
        return vendor, payload

    def fixture_homed(self, *, slow_z=False):
        vendor, payload = self.fixture_vendor()
        if slow_z:
            vendor.ini_values["JOINT_2", "HOME_SEARCH_VEL"] = "3.5"
            for section in ("JOINT_2", "AXIS_Z"):
                vendor.ini_values[section, "MAX_VELOCITY"] = "5"
        vendor, controller = self.pending(vendor)
        self.assertTrue(controller.dispatch("machine.manual-home-confirm", {"confirmed": True}))
        vendor.confirm()
        controller.poll()
        vendor.confirm()
        vendor.status.motion_mode = vendor.TRAJ_MODE_TELEOP
        status = controller.poll()
        self.assertTrue(status["orbitDemoFixture"])
        self.assertTrue(status["capabilities"]["program.orbit-demo"], status["orbitDemoReason"])
        self.assertEqual([m for m, _ in vendor.calls], ["unhome", "home", "home", "home"])
        return vendor, controller, payload

    def test_fixture_orders_xyz_before_rotation_and_never_starts_spindle(self):
        for slow_z in (True, False):
            with self.subTest(slow_z=slow_z):
                self.check_fixture_path(slow_z)

    def check_fixture_path(self, slow_z):
        vendor, controller, payload = self.fixture_homed(slow_z=slow_z)
        self.assertTrue(controller.dispatch("program.orbit-demo", payload))
        s = vendor.status
        axes = []
        expected = ["o501 if [#<_task> EQ 0]", "G21 G90 G94 G40 G49 G61.1"]
        for _ in range(80):
            method, (kind, mode, axis, speed, distance) = vendor.calls[-1]
            self.assertEqual((method, kind, mode), ("jog", vendor.JOG_INCREMENT, 0))
            self.assertTrue(0 < distance <= 15)
            if not axes or axes[-1] != axis:
                axes.append(axis)
            if axis > 2:
                self.assertEqual(s.position[:3], [180, 125, -15])
                self.assertEqual(abs(speed), 3 if axis == 4 else 3.6)
            else:
                self.assertEqual(speed, (5, 5, -2.5)[axis])
                self.assertEqual(s.position[4:6], [0, 0])
                if axis == 2:
                    self.assertEqual(s.position[:2], [180, 125])
            vendor.confirm()
            before = len(vendor.calls)
            s.position[axis] += distance if speed > 0 else -distance
            kind = "G53" if axis < 3 else "G91"
            target = s.position[axis] if axis < 3 else (distance if speed > 0 else -distance)
            expected.append(f"{kind} G1 {'XYZABC'[axis]}{target:g} F{abs(speed) * 60:g}")
            controller.poll()
            self.assertEqual(len(vendor.calls), before)
            s.actual_position[axis] = s.position[axis]
            status = controller.poll()
            if not status["orbitDemoActive"]:
                break
        self.assertEqual(status["commandState"], "completed")
        self.assertEqual(axes[:4], [0, 1, 2, 5])
        self.assertEqual(s.position[:6], [180, 125, -15, 0, 0, -360])
        expected.extend(["G90", "o501 endif", "M2"])
        program = Path(__file__).resolve().parents[3] / "3dlist/01 Orbit 50/Orbit50-XYZBC.gcode"
        lines = program.read_text(encoding="ascii").splitlines()
        self.assertEqual([line for line in lines if not line.startswith("(")], expected)
        self.assertFalse(controller.dispatch("program.orbit-demo", payload))

    def test_fixture_requires_fresh_manual_zero_and_exact_local_consent(self):
        action = "program.orbit-demo"
        vendor, payload = self.fixture_vendor()
        vendor.status.motion_mode = vendor.TRAJ_MODE_TELEOP
        self.assertFalse(Controller(module=vendor).dispatch(action, payload))
        self.assertEqual(vendor.calls, [])
        other, controller, old = self.orbit_ready()
        path = Path(__file__).resolve().parents[3] / "3dlist/01 Orbit 50/Orbit50-XYZBC.gcode"
        self.assertFalse(controller.dispatch("file.open", {"path": str(path)}))
        self.assertIn("专用入口", controller.snapshot["commandMessage"])
        self.assertFalse(controller.dispatch(action, {**old, "fixture": payload["fixture"]}))
        self.assertEqual(other.calls, [])
        for case in ("legacy", "position", "serial", "path", "disconnect"):
            vendor, controller, payload = self.fixture_homed()
            if case == "legacy":
                del payload["fixture"]
            elif case == "position":
                vendor.status.position[0] = vendor.status.actual_position[0] = 1
                payload["parkedXYZ"][0] = 1
            elif case == "serial":
                vendor.status.echo_serial_number += 1
            elif case == "disconnect":
                vendor.available = False
                controller.poll()
                vendor.available = True
            else:
                payload["target"] = [180, 125, -15]
            self.assertFalse(controller.dispatch(action, payload), case)
            self.assertEqual(len(vendor.calls), 4)

    def test_fixture_cancels_on_cross_axis_motion_before_descent(self):
        vendor, controller, payload = self.fixture_homed()
        self.assertTrue(controller.dispatch("program.orbit-demo", payload))
        vendor.status.actual_position[1] = 0.001
        status = controller.poll()
        self.assertFalse(status["orbitDemoActive"])
        self.assertEqual(vendor.calls[-1], ("jog", (vendor.JOG_STOP, 0, 0)))
        vendor.confirm()
        controller.poll()
        self.assertEqual(len(vendor.calls), 6)

    def test_fixture_keeps_emergency_stop_available_and_cancels_the_sequence(self):
        vendor, controller, payload = self.fixture_homed()
        self.assertTrue(controller.dispatch("program.orbit-demo", payload))
        status = controller.poll()
        for action in ("machine.estop", "program.stop", "jog.stop"):
            self.assertTrue(status["capabilities"][action])
        self.assertTrue(controller.dispatch("machine.estop", {"enabled": True}))
        self.assertEqual(
            vendor.calls[-2:],
            [
                ("jog", (vendor.JOG_STOP, 0, 0)),
                ("state", (vendor.STATE_ESTOP,)),
            ],
        )
        vendor.confirm()
        self.assertFalse(controller.poll()["orbitDemoActive"])
        self.assertEqual(len(vendor.calls), 7)

    def test_fixture_checks_tool_before_homing(self):
        vendor, _ = self.fixture_vendor()
        vendor.status.tool_in_spindle = 1
        controller = Controller(module=vendor)
        self.assertFalse(controller.poll()["capabilities"]["machine.power-and-home"])
        self.assertFalse(
            controller.dispatch("machine.power-and-home", {"clearanceConfirmed": True})
        )
        self.assertEqual(vendor.calls, [])

    def test_fast_z_requires_exact_fixture_and_checked_limits(self):
        for section, field, value in (
            ("BETTERCNC_HOMING", "ORBIT_50_FIXTURE", None),
            ("BETTERCNC_HOMING", "ORBIT_50_FIXTURE", "other"),
            ("JOINT_2", "HOME_SEARCH_VEL", "3.5"),
            ("AXIS_Z", "MAX_VELOCITY", "5"),
            ("JOINT_2", "MAX_VELOCITY", "5"),
            ("JOINT_2", "MAX_ACCELERATION", "100"),
            ("JOINT_2", "HOME_LATCH_VEL", "4"),
            ("JOINT_1", "HOME_SEARCH_VEL", "-12"),
            ("AXIS_X", "MAX_LIMIT", "179"),
        ):
            vendor, _ = self.fixture_vendor()
            vendor.ini_values[section, field] = value
            controller = Controller(module=vendor)
            self.assertFalse(controller.poll()["homingConfigured"], field)
            self.assertFalse(
                controller.dispatch("machine.power-and-home", {"clearanceConfirmed": True})
            )
            self.assertEqual(vendor.calls, [])

    def test_orbit_only_indexes_bc_after_each_confirmed_arrival(self):
        vendor, controller, payload = self.orbit_ready()
        action = "program.orbit-demo"
        status = controller.poll()
        self.assertTrue(status["capabilities"][action], status["orbitDemoReason"])
        self.assertTrue(controller.dispatch(action, payload))
        peak = 0
        s = vendor.status
        for i in range(50):
            method, args = vendor.calls[-1]
            self.assertEqual(method, "jog")
            kind, mode, axis, velocity, distance = args
            self.assertEqual((kind, mode), (vendor.JOG_INCREMENT, 0))
            self.assertIn(axis, (4, 5))
            self.assertEqual(abs(velocity), 3)
            self.assertTrue(0 < distance <= 15)
            vendor.confirm()
            self.assertTrue(controller.poll()["orbitDemoActive"])
            self.assertEqual(len(vendor.calls), i + 1)
            for pos in (s.position, s.actual_position):
                pos[axis] += distance if velocity > 0 else -distance
            peak = max(peak, s.position[4])
            self.assertTrue(0 <= s.position[4] <= 70)
            self.assertTrue(-360 <= s.position[5] <= 0)
            status = controller.poll()
            if not status["orbitDemoActive"]:
                break
        self.assertEqual(status["commandState"], "completed")
        self.assertEqual((peak, s.position[4:6]), (70, [0, -360]))
        controller.poll()
        self.assertEqual(len(vendor.calls), i + 1)

    def test_orbit_requires_exact_park_and_no_program_or_motion_arguments(self):
        vendor, controller, payload = self.orbit_ready()
        for change in (
            {"clearanceConfirmed": 1},
            {"path": "file.ngc"},
            {"velocity": 5},
            {"parkedXYZ": [1, 2, -3.001]},
            {"parkedXYZ": [1, 2, float("nan")]},
            {"parkedXYZ": [True, 2, -3]},
        ):
            self.assertFalse(controller.dispatch("program.orbit-demo", {**payload, **change}))
        self.assertEqual(vendor.calls, [])

    def test_orbit_checks_c_speed_separately_from_b(self):
        for section, field in (
            ("AXIS_C", "MAX_VELOCITY"),
            ("JOINT_4", "MAX_VELOCITY"),
            ("BETTERCNC_JOG", "C_DEG_S"),
        ):
            vendor, payload = self.fixture_vendor()
            vendor.ini_values[section, field] = "3.5"
            vendor.status.motion_mode = vendor.TRAJ_MODE_TELEOP
            controller = Controller(module=vendor)
            self.assertIn("速度上限", controller.poll()["orbitDemoReason"])
            self.assertFalse(controller.poll()["capabilities"]["program.orbit-demo"])
            self.assertFalse(controller.dispatch("program.orbit-demo", payload))
            self.assertEqual(vendor.calls, [])
        vendor, controller, payload = self.orbit_ready()
        vendor.ini_values["BETTERCNC_JOG", "B_DEG_S"] = "3"
        vendor.ini_values["BETTERCNC_JOG", "C_DEG_S"] = "3"
        self.assertTrue(controller.dispatch("program.orbit-demo", payload))
        self.assertEqual(vendor.calls, [("jog", (vendor.JOG_INCREMENT, 0, 5, -3, 15))])

    def test_orbit_fails_closed_without_ready_machine(self):
        for condition in ("tool", "unhomed", "override", "angle", "limited", "busy", "joint"):
            vendor, controller, payload = self.orbit_ready()
            s = vendor.status
            if condition == "tool":
                s.tool_in_spindle = 1
            elif condition == "unhomed":
                s.homed[4] = 0
            elif condition == "override":
                s.joint[1]["override_limits"] = True
            elif condition == "angle":
                s.position[4] = 1
            elif condition == "limited":
                del vendor.ini_values["AXIS_C", "WRAPPED_ROTARY"]
            elif condition == "busy":
                s.inpos = False
            else:
                s.motion_mode = vendor.TRAJ_MODE_FREE
            self.assertFalse(controller.dispatch("program.orbit-demo", payload), condition)
            self.assertEqual(vendor.calls, [])

    def test_orbit_cancels_all_remaining_steps_and_requests_stop(self):
        for event in (
            "drift",
            "target",
            "limit",
            "spindle",
            "other",
            "lost",
            "lease",
            "stop",
            "estop",
        ):
            vendor, controller, payload = self.orbit_ready()
            self.assertTrue(controller.dispatch("program.orbit-demo", payload))
            s = vendor.status
            vendor.confirm()
            if event == "drift":
                s.actual_position[2] -= 0.001
            elif event == "target":
                s.position[0] += 1
            elif event == "limit":
                s.joint[1]["max_hard_limit"] = True
            elif event == "spindle":
                s.spindle[0]["speed"] = 500
            elif event == "other":
                s.echo_serial_number += 1
            elif event == "lost":
                vendor.available = False
            elif event == "lease":
                controller.stop_jog()
            elif event == "stop":
                self.assertTrue(controller.dispatch("program.stop", {}))
            else:
                s.estop = True
            self.assertFalse(controller.poll()["orbitDemoActive"], event)
            self.assertIn(("jog", (vendor.JOG_STOP, 0, 5)), vendor.calls, event)
            vendor.available = True
            vendor.confirm()
            controller.poll()
            increments = [a for m, a in vendor.calls if m == "jog" and a[0] == vendor.JOG_INCREMENT]
            self.assertEqual(len(increments), 1, event)

    def test_wrapped_c_still_requires_manual_confirmation_after_xyz(self):
        vendor, controller = self.pending(self.wrapped_profile())
        status = controller.poll()
        self.assertIsNone(status["axisLimits"]["C"]["min"])
        self.assertIsNone(status["axisLimits"]["C"]["max"])
        self.assertTrue(status["axisLimits"]["C"]["wrappedRotary"])
        self.assertNotIn("wrappedRotary", status["axisLimits"]["B"])
        self.assertEqual(status["axisLimits"]["B"]["min"], -90)
        self.assertTrue(controller.dispatch("machine.manual-home-confirm", {"confirmed": True}))
        for joint in (3, 4):
            self.assertEqual(vendor.calls[-1], ("home", (joint,)))
            vendor.confirm()
            status = controller.poll()
            self.assertEqual(status["homeAllHomed"], joint == 4)

    def test_wrapped_c_rejects_mixed_limits_bad_flags_and_search(self):
        for section, field, value in [
            ("AXIS_C", "WRAPPED_ROTARY", "0"),
            ("AXIS_C", "WRAPPED_ROTARY", "2"),
            ("AXIS_C", "TYPE", "LINEAR"),
            ("AXIS_C", "MEASURED_TRAVEL_DEG", "180"),
            ("AXIS_C", "MAX_LIMIT", "90"),
            ("JOINT_4", "MIN_LIMIT", "-90"),
            ("JOINT_4", "HOME_SEARCH_VEL", "1"),
            ("JOINT_4", "HOME_SEQUENCE", "2"),
            ("JOINT_4", "WRAPPED_ROTARY", "1"),
            ("AXIS_B", "WRAPPED_ROTARY", "1"),
            ("JOINT_3", "MIN_LIMIT", "-180"),
            ("AXIS_X", "WRAPPED_ROTARY", "1"),
        ]:
            with self.subTest(section=section, field=field, value=value):
                vendor = self.wrapped_profile()
                vendor.ini_values[section, field] = value
                controller = Controller(module=vendor)
                self.assertFalse(controller.poll()["homingConfigured"])
                self.assertFalse(
                    controller.dispatch("machine.power-and-home", {"clearanceConfirmed": True})
                )
                self.assertFalse(vendor.calls)

    def test_rotary_confirmation_requires_idle_then_observes_each_ack(self):
        vendor, controller = self.pending()
        confirm = "machine.manual-home-confirm"
        payload = {"confirmed": True}
        jog = {"axis": "B", "velocity": 0.5, "direction": -1, "manualHoming": True}
        self.assertFalse(controller.dispatch("jog.start", {**jog, "axis": "Z"}))
        self.assertFalse(controller.dispatch("jog.start", {**jog, "velocity": 2}))
        self.assertFalse(controller.dispatch(confirm, {"confirmed": 1}))
        self.assertTrue(controller.dispatch("jog.start", jog))
        self.assertEqual(vendor.calls[-1][1][1:], (1, 3, -0.5))
        vendor.confirm()
        controller.poll()
        self.assertFalse(controller.dispatch(confirm, payload))
        controller.stop_jog()
        vendor.confirm()
        controller.poll()
        self.assertTrue(controller.dispatch(confirm, payload))
        self.assertEqual(vendor.calls[-1], ("home", (3,)))
        vendor.confirm()
        self.assertFalse(controller.poll()["capabilities"]["program.run"])
        self.assertEqual(vendor.calls[-1], ("home", (4,)))
        vendor.confirm()
        s = controller.poll()
        self.assertEqual(s["manualHomingAxes"], [])
        self.assertTrue(s["homeAllHomed"])
        self.assertTrue(s["capabilities"]["program.run"])
        self.assertFalse(controller.dispatch(confirm, payload))

    def test_screen_stop_reset_does_not_enable_or_restart_a_homed_machine(self):
        vendor = z_first_profile()
        controller = Controller(module=vendor)
        action = "program.run-homed"
        payload = {"file": vendor.status.file}
        self.assertTrue(controller.poll()["capabilities"][action])
        self.assertTrue(controller.dispatch("machine.estop", {"enabled": True}))
        vendor.confirm()
        self.assertFalse(controller.poll()["capabilities"][action])
        self.assertFalse(controller.dispatch(action, payload))
        self.assertTrue(controller.dispatch("machine.estop", {"enabled": False}))
        vendor.confirm()
        cleared = controller.poll()
        self.assertFalse(cleared["estop"])
        self.assertFalse(cleared["powered"])
        self.assertFalse(cleared["capabilities"][action])
        self.assertEqual(len(vendor.calls), 2)
        self.assertTrue(controller.dispatch("machine.power", {"enabled": True}))
        vendor.confirm()
        self.assertTrue(controller.poll()["capabilities"][action])
        self.assertFalse(controller.dispatch(action, {"file": "/machine/other.ngc"}))
        self.assertTrue(controller.dispatch(action, payload))
        self.assertEqual(vendor.calls[-1], ("mode", (vendor.MODE_AUTO,)))
        vendor.confirm()
        controller.poll()
        self.assertEqual(vendor.calls[-1], ("auto", (vendor.AUTO_RUN, 0)))
        self.assertNotIn("home", [call[0] for call in vendor.calls])

    def test_cancel_estop_and_lost_home_prevent_later_confirmation(self):
        for condition in ("cancel", "estop", "limit", "lost"):
            vendor, controller = self.pending()
            if condition == "cancel":
                self.assertTrue(controller.dispatch("machine.manual-home-cancel"))
            elif condition == "estop":
                vendor.status.estop = True
            elif condition == "limit":
                vendor.status.joint[0]["max_hard_limit"] = True
            else:
                vendor.status.homed[2] = 0
            self.assertEqual(controller.poll()["manualHomingAxes"], [])
            self.assertFalse(
                controller.dispatch("machine.manual-home-confirm", {"confirmed": True})
            )
            self.assertEqual(len(vendor.calls), 2)

    def test_manual_jog_cannot_become_an_ordinary_jog_after_cancellation(self):
        vendor, controller = self.pending()
        jog = {"axis": "C", "velocity": 0.5, "direction": 1}
        self.assertFalse(controller.dispatch("jog.start", jog))
        self.assertTrue(controller.dispatch("machine.manual-home-cancel"))
        self.assertFalse(controller.dispatch("jog.start", {**jog, "manualHoming": True}))
        self.assertEqual(len(vendor.calls), 2)

    def test_switch_after_unhome_prevents_search(self):
        vendor = z_first_profile()
        controller = Controller(module=vendor)
        payload = {"clearanceConfirmed": True}
        self.assertTrue(controller.dispatch("machine.power-and-home", payload))
        vendor.confirm()
        vendor.status.joint[2]["min_hard_limit"] = True
        self.assertEqual(controller.poll()["commandState"], "error")
        self.assertEqual(vendor.calls, [("unhome", (-1,))])

    def test_no_shortcuts_or_unverified_plans(self):
        vendor = z_first_profile()
        controller = Controller(module=vendor)
        for action in (
            "machine.home-X",
            "machine.home-Z",
            "machine.home-B",
            "machine.home-C",
            "machine.manual-home-confirm",
            "machine.home-all",
        ):
            self.assertFalse(controller.dispatch(action))
        self.assertEqual(vendor.calls, [])
        for section, key, value in [
            ("BETTERCNC_HOMING", "MANUAL_HOMING", "CC"),
            ("BETTERCNC_HOMING", "HOMING_SPEEDS_VERIFIED", "NO"),
            ("BETTERCNC_HOMING", "SWITCH_INPUTS_VERIFIED", "NO"),
            ("JOINT_2", "HOME_SEQUENCE", "2"),
            ("JOINT_0", "HOME_SEARCH_VEL", "-15"),
            ("JOINT_2", "HOME_OFFSET", "-5"),
            ("JOINT_3", "HOME_SEQUENCE", "3"),
            ("JOINT_4", "HOME_SEARCH_VEL", "1"),
            ("JOINT_4", "HOME_OFFSET", "5"),
            ("AXIS_Z", "MIN_LIMIT", "-45"),
        ]:
            vendor = z_first_profile()
            vendor.ini_values[section, key] = value
            controller = Controller(module=vendor)
            self.assertFalse(
                controller.dispatch("machine.power-and-home", {"clearanceConfirmed": True})
            )
            self.assertEqual(vendor.calls, [])


# END: StagedHomingTests
# --------#


if __name__ == "__main__":
    unittest.main()
