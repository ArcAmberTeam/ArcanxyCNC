//! Explicit commissioning stages for the five-axis Zhulong installation.
use super::{require, Settings};
use crate::ini;
use serde::{Deserialize, Serialize};
use std::io;

pub(super) const ENTRY: &str = "generated/runtime.json";

#[derive(Clone, Default, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub(super) struct Verification {
    pub safety_chain: bool,
    pub switch_inputs: bool,
    pub drive_wiring_and_scale: bool,
    pub motor_mapping: bool,
    pub motor_directions: bool,
    pub homing_speeds: bool,
}

//--------//
// BEGIN: RuntimeProfile
impl Settings {
    // Acceptance must be a separate save against the exact reviewed configuration.
    pub(super) fn require_reviewed_settings(&self, mut old: Self) -> io::Result<()> {
        if self.launcher.mode != "setup" {
            old.launcher.mode.clone_from(&self.launcher.mode);
            old.launcher.verification = self.launcher.verification.clone();
            require(
                old.revision()? == self.revision()?,
                "请先在 setup 保存参数，核实后单独保存运行模式与验收结果",
            )?;
        }
        Ok(())
    }

    pub(super) fn running(&self, count: u8, card: bool) -> io::Result<bool> {
        if self.launcher.mode == "setup" {
            require(
                self.launcher.verification == Verification::default(),
                "返回 setup 时请清除现场验收结果",
            )?;
            return Ok(false);
        }
        if count != self.launcher.selected_axis_count {
            return Ok(false);
        }
        let v = &self.launcher.verification;
        require(
            count == 5 && card && self.launcher.profiles[&count].zhulong_z_first.is_some(),
            "运行模式需要完整的烛龙五轴方案和 Mesa 配置",
        )?;
        require(
            v.safety_chain && v.switch_inputs && v.drive_wiring_and_scale,
            "点动前需现场核实硬件急停、Z 防坠、限位、接线、脉冲时序及当量",
        )?;
        if self.launcher.mode == "ready" {
            require(
                v.motor_mapping && v.motor_directions && v.homing_speeds,
                "回零前需现场核实电机映射、方向、距离和寻零制动余量",
            )?;
        } else {
            require(
                !v.motor_mapping && !v.motor_directions && !v.homing_speeds,
                "jog 模式请保留回零验收项为 false",
            )?;
        }
        Ok(true)
    }

    pub(super) fn prepare_runtime(&self, text: &mut String) -> io::Result<()> {
        let jog = self.launcher.mode == "jog";
        let accepted = if jog { "NO" } else { "YES" };
        for (key, value) in [
            ("RUNTIME_MODE", if jog { "JOG" } else { "READY" }),
            ("SAFETY_CHAIN_VERIFIED", "YES"),
            ("DRIVE_WIRING_AND_SCALE_VERIFIED", "YES"),
            ("SWITCH_INPUTS_VERIFIED", "YES"),
            ("MOTOR_MAPPING_VERIFIED", accepted),
            ("MOTOR_DIRECTIONS_VERIFIED", accepted),
            ("HOMING_SPEEDS_VERIFIED", accepted),
        ] {
            *text = ini::set(text, "BETTERCNC_HOMING", key, value)?;
        }
        if let Some(jog) = &self.launcher.profiles[&5].jog_mm_s {
            for (key, speed, maximum) in [("XY_MM_S", jog.xy, 15.0), ("Z_MM_S", jog.z, 5.0)] {
                require(
                    speed.is_finite() && speed > 0.0 && speed <= maximum,
                    "点动目标必须大于零，XY 上限 15，Z 上限 5 mm/s",
                )?;
                *text = ini::set(text, "BETTERCNC_JOG", key, &speed.to_string())?;
            }
        }
        let mut linear = 0.0_f64;
        let mut angular = 0.0_f64;
        for (index, axis) in "XYZBC".chars().enumerate() {
            let joint = format!("JOINT_{index}");
            let coord = format!("AXIS_{axis}");
            let value = |key| super::homing::number(text, &joint, key);
            let scale = value("STEP_SCALE")?.abs();
            let speed = value("MAX_VELOCITY")?;
            require(
                self.motors[&5][&axis.to_string()].contains_key("drive")
                    && speed > 0.0
                    && scale > 0.0
                    && speed * scale <= 75000.0
                    && value("MAX_ACCELERATION")? > 0.0
                    && (super::homing::wrapped_c(text, axis)
                        || value("MAX_LIMIT")? - value("MIN_LIMIT")? > 5.0),
                "请核对电机通道、当量、软限位及步进脉冲频率",
            )?;
            if !jog && index < 3 {
                require(
                    speed >= value("HOME_SEARCH_VEL")?.abs().max(2.0),
                    "寻零、退让速度超出轴上限",
                )?;
            }
            // Preserve the angular target before the commissioning cap replaces MAX_VELOCITY.
            if index >= 3 && speed > 0.5 && self.launcher.profiles[&5].jog_mm_s.is_some() {
                *text = ini::set(
                    text,
                    "BETTERCNC_JOG",
                    &format!("{axis}_DEG_S"),
                    &speed.min(5.0).to_string(),
                )?;
            }
            let effective = if jog { speed.min(0.5) } else { speed };
            if index < 3 {
                linear = linear.max(effective);
            } else {
                angular = angular.max(effective);
            }
            for section in [&joint, &coord] {
                *text = ini::set(text, section, "MAX_VELOCITY", &effective.to_string())?;
            }
            *text = ini::set(text, &joint, "MIN_FERROR", "0.05")?;
            *text = ini::set(text, &joint, "FERROR", "0.25")?;
            // LinuxCNC 2.9 reads VOLATILE_HOME as an integer, unlike HOME_USE_INDEX.
            *text = ini::set(text, &joint, "VOLATILE_HOME", "1")?;
        }
        for section in ["TRAJ", "DISPLAY"] {
            for (unit, speed) in [("LINEAR", linear), ("ANGULAR", angular)] {
                *text = ini::set(
                    text,
                    section,
                    &format!("MAX_{unit}_VELOCITY"),
                    &speed.to_string(),
                )?;
                *text = ini::set(
                    text,
                    section,
                    &format!("DEFAULT_{unit}_VELOCITY"),
                    &speed.min(0.5).to_string(),
                )?;
            }
        }
        *text = ini::set(text, "TRAJ", "NO_FORCE_HOMING", "0")?;
        *text = ini::set(
            text,
            "DISPLAY",
            "PROGRAM_PREFIX",
            "/var/lib/betterlinuxcnc/programs",
        )?;
        text.push_str("\n[EMC]\nMACHINE = ArcnOS XYZBC\nVERSION = 1.1\nDEBUG = 0\n\n\
            [TASK]\nTASK = milltask\nCYCLE_TIME = 0.010\n\n\
            [RS274NGC]\nPARAMETER_FILE = /var/lib/betterlinuxcnc/machine/linuxcnc.var\n\n\
            [EMCIO]\nEMCIO = io\nCYCLE_TIME = 0.100\nTOOL_TABLE = /var/lib/betterlinuxcnc/machine/tool.tbl\n");
        ini::validate(text)
    }
}
// END: RuntimeProfile
//--------//

pub(super) fn connect(
    hal: &mut String,
    joint: usize,
    pin: &str,
    speed: &str,
    accel: &str,
) -> io::Result<()> {
    let headroom = |n: &str| n.parse::<f64>().map(|n| n * 1.25).map_err(io::Error::other);
    let velocity = headroom(speed)?;
    let acceleration = headroom(accel)?;
    require(
        velocity.is_finite() && acceleration.is_finite(),
        "步进速度或加速度超出范围",
    )?;
    hal.push_str(&format!(
        "setp {pin}.control-type 0\nsetp {pin}.step_type 0\n\
         setp {pin}.dirsetup 10000\nsetp {pin}.dirhold 10000\n\
         setp {pin}.steplen 5000\nsetp {pin}.stepspace 5000\n\
         setp {pin}.maxvel {velocity}\nsetp {pin}.maxaccel {acceleration}\n\
         net j{joint}-cmd joint.{joint}.motor-pos-cmd => {pin}.position-cmd\n\
         net j{joint}-fb {pin}.position-fb => joint.{joint}.motor-pos-fb\n\
         net j{joint}-enable joint.{joint}.amp-enable-out => {pin}.enable\n\
         net mesa-link-fault => joint.{joint}.amp-fault-in\n"
    ));
    Ok(())
}
