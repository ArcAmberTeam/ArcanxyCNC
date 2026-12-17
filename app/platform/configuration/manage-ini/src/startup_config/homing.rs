//! Compile the offline switch plan without asserting commissioning or enabling drives.
use super::{require, Profile};
use crate::ini;
use serde::{Deserialize, Serialize};
use std::io;

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct ZFirst {
    xy_search_mm_s: f64,
    z_search_mm_s: f64,
}

const SECTION: &str = "BETTERCNC_HOMING";

fn number(text: &str, section: &str, key: &str) -> io::Result<f64> {
    ini::get(text, section, key)
        .and_then(|value| value.parse::<f64>().ok())
        .filter(|value| value.is_finite())
        .ok_or_else(|| io::Error::other(format!("缺少有效的 {section}.{key}")))
}

fn home_values(text: &mut String, joint: &str, sequence: &str, offset: &str) -> io::Result<()> {
    for (key, value) in [("HOME_SEQUENCE", sequence), ("HOME_OFFSET", offset)] {
        require(
            ini::get(text, joint, key).is_none_or(|old| old == value),
            "回零顺序或偏移与所选方案冲突",
        )?;
        *text = ini::set(text, joint, key, value)?;
    }
    *text = ini::set(text, joint, "HOME", "0")?;
    *text = ini::set(text, joint, "HOME_USE_INDEX", "NO")?;
    Ok(())
}

//--------//
// BEGIN: HomingPlan
impl Profile {
    pub(super) fn homing(&self, text: &mut String, hal: &mut String, mesa: bool) -> io::Result<()> {
        let manual: String = self.manual_homing.iter().collect();
        if manual.is_empty() && self.zhulong_z_first.is_none() {
            return Ok(());
        }
        require(
            self.axes.strip_prefix("XYZ") == Some(manual.as_str()),
            "手动回零轴必须与方案的旋转轴一致，按关节顺序填写且不能重复",
        )?;
        if !manual.is_empty() {
            *text = ini::set(text, SECTION, "MANUAL_HOMING", &manual)?;
        }
        for (index, axis) in self.axes.chars().enumerate().skip(3) {
            let joint = format!("JOINT_{index}");
            home_values(text, &joint, "101", "0")?;
            for key in ["HOME_SEARCH_VEL", "HOME_LATCH_VEL"] {
                *text = ini::set(text, &joint, key, "0")?;
            }
            if self.zhulong_z_first.is_some() {
                let section = format!("AXIS_{axis}");
                require(
                    number(text, &section, "MEASURED_TRAVEL_DEG")? == 180.0,
                    "旋转轴总行程应为 180°",
                )?;
                for section in [&section, &joint] {
                    require(
                        number(text, section, "MIN_LIMIT")? == -90.0
                            && number(text, section, "MAX_LIMIT")? == 90.0,
                        "旋转轴和关节均需配置 ±90° 行程",
                    )?;
                }
            }
        }
        if let Some(plan) = &self.zhulong_z_first {
            plan.render(text)?;
            if mesa {
                switch_inputs(hal);
            }
        }
        Ok(())
    }
}

impl ZFirst {
    fn render(&self, text: &mut String) -> io::Result<()> {
        for (key, value) in [
            ("PROFILE", "zhulong-v2"),
            ("CONFIGURATION_REVISION", "zhulong-z-first-v1"),
            ("TRAVEL_SOURCE", "SWITCH_TO_SWITCH"),
            ("SWITCH_INPUTS_VERIFIED", "NO"),
            ("HOMING_SPEEDS_VERIFIED", "NO"),
        ] {
            *text = ini::set(text, SECTION, key, value)?;
        }
        text.push_str(
            "\n[EMCMOT]\nEMCMOT = motmod\nHOMEMOD = zhulong_homing\nSERVO_PERIOD = 1000000\n",
        );
        require(
            self.xy_search_mm_s > self.z_search_mm_s
                && self.xy_search_mm_s <= 15.0
                && self.z_search_mm_s > 0.5
                && self.z_search_mm_s <= 5.0,
            "寻零速度应满足 0.5 < Z ≤ 5 且 Z < XY ≤ 15 mm/s",
        )?;
        for (index, axis) in "XYZ".chars().enumerate() {
            let z = axis == 'Z';
            let joint = format!("JOINT_{index}");
            let travel = number(text, SECTION, &format!("TRAVEL_{axis}_MM"))?;
            let speed = if z {
                self.z_search_mm_s
            } else {
                -self.xy_search_mm_s
            };
            let acceleration = number(text, &joint, "MAX_ACCELERATION")?;
            require(
                travel > 15.0
                    && acceleration > 0.0
                    && speed * speed / (2.0 * acceleration) + speed.abs() * 0.010 <= 0.5,
                "请检查开关间距、寻零速度与制动余量",
            )?;
            let min = number(text, &joint, "MIN_LIMIT")?;
            let max = number(text, &joint, "MAX_LIMIT")?;
            require(
                if z {
                    min >= 10.0 - travel && max == 0.0
                } else {
                    min == 0.0 && max <= travel - 10.0
                },
                "XYZ 软限位需在两端开关以内各保留 5 mm",
            )?;
            home_values(
                text,
                &joint,
                if z { "1" } else { "2" },
                if z { "5" } else { "-5" },
            )?;
            for (key, value) in [
                ("HOME_SEARCH_VEL", speed.to_string()),
                ("HOME_LATCH_VEL", if z { "0.5" } else { "-0.5" }.into()),
                ("HOME_BACKOFF_VEL", "2".into()),
                ("HOME_FINAL_VEL", "2".into()),
                ("HOME_IGNORE_LIMITS", "YES".into()),
            ] {
                *text = ini::set(text, &joint, key, &value)?;
            }
        }
        ini::validate(text)
    }
}
// END: HomingPlan
//--------//

fn switch_inputs(hal: &mut String) {
    // Only the input path is staged. No E-stop loopback, step commands or enable nets.
    hal.push_str(
        "\nloadrt [KINS]KINEMATICS\n\
        loadrt [EMCMOT]EMCMOT servo_period_nsec=[EMCMOT]SERVO_PERIOD num_joints=[KINS]JOINTS\n\
        loadrt debounce cfg=6\nsetp debounce.0.delay 5\nsetp motion.homing-inhibit true\n\
        addf hm2_7i92.0.read servo-thread\naddf debounce.0 servo-thread\n\
        addf motion-command-handler servo-thread\naddf motion-controller servo-thread\n",
    );
    for (joint, (axis, neg, pos)) in [('x', 20, 23), ('y', 21, 24), ('z', 22, 31)]
        .into_iter()
        .enumerate()
    {
        hal.push_str(&format!(
            "setp joint.{joint}.home-backoff-vel [JOINT_{joint}]HOME_BACKOFF_VEL\n"
        ));
        for (side, pin, channel) in [("neg", neg, joint * 2), ("pos", pos, joint * 2 + 1)] {
            let home = if (axis == 'z') == (side == "pos") {
                format!(" joint.{joint}.home-sw-in")
            } else {
                String::new()
            };
            hal.push_str(&format!(
                "net {axis}-{side}-raw hm2_7i92.0.gpio.{pin:03}.in => debounce.0.{channel}.in\n\
                 net {axis}-{side}-limit debounce.0.{channel}.out => joint.{joint}.{side}-lim-sw-in{home}\n"
            ));
        }
    }
}
