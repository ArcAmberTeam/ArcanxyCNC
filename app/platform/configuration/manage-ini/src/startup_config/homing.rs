//! Compile the offline switch plan without asserting commissioning or enabling drives.
use super::{require, Profile};
use crate::ini;
use serde::{Deserialize, Serialize};
use std::io;

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct ZFirst {
    // Planning metadata only. Never substitute a requested feed for the commissioning speed.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    xy_target_mm_s: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    z_target_mm_s: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    latch_target_mm_s: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    xy_latch_target_mm_s: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    z_latch_target_mm_s: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    xy_retreat_mm: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    z_retreat_mm: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    xy_retreat_mm_s: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    z_retreat_mm_s: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    orbit_50_fixture: Option<String>,
    xy_search_mm_s: f64,
    z_search_mm_s: f64,
}

const SECTION: &str = "BETTERCNC_HOMING";

//--------//
// BEGIN: LimitInputs
#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct LimitInputs {
    x_neg: u8,
    x_pos: u8,
    y_neg: u8,
    y_pos: u8,
    z_neg: u8,
    z_pos: u8,
}

// Older installations used this fixed wiring before the map was editable.
impl Default for LimitInputs {
    fn default() -> Self {
        Self {
            x_neg: 20,
            x_pos: 23,
            y_neg: 21,
            y_pos: 24,
            z_neg: 22,
            z_pos: 31,
        }
    }
}

impl LimitInputs {
    fn axes(&self) -> [(char, u8, u8); 3] {
        [
            ('x', self.x_neg, self.x_pos),
            ('y', self.y_neg, self.y_pos),
            ('z', self.z_neg, self.z_pos),
        ]
    }

    pub(super) fn validate(&self, stop: Option<u8>) -> io::Result<()> {
        let mut used = std::collections::BTreeSet::new();
        for (_, neg, pos) in self.axes() {
            for pin in [neg, pos] {
                require(
                    (20..=33).contains(&pin),
                    "烛龙限位输入必须使用 GPIO20 至 GPIO33",
                )?;
                require(used.insert(pin), "限位 GPIO 不能重复")?;
                require(Some(pin) != stop, "限位与外置急停不能共用 GPIO")?;
            }
        }
        Ok(())
    }
}
// END: LimitInputs
//--------//

pub(super) fn number(text: &str, section: &str, key: &str) -> io::Result<f64> {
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

pub(super) fn wrapped_c(text: &str, axis: char) -> bool {
    axis == 'C' && ini::get(text, "AXIS_C", "WRAPPED_ROTARY") == Some("1")
}

//--------//
// BEGIN: HomingPlan
impl Profile {
    pub(super) fn homing(
        &self,
        text: &mut String,
        hal: &mut String,
        inputs: Option<&LimitInputs>,
    ) -> io::Result<()> {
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
                if wrapped_c(text, axis) {
                    require(
                        [
                            "ESTIMATED_TRAVEL",
                            "MEASURED_TRAVEL_DEG",
                            "MIN_LIMIT",
                            "MAX_LIMIT",
                        ]
                        .iter()
                        .all(|key| ini::get(text, &section, key).is_none())
                            && ini::get(text, &joint, "MIN_LIMIT").is_none()
                            && ini::get(text, &joint, "MAX_LIMIT").is_none(),
                        "连续旋转的 C 轴请移除行程、min/max 和 angleMin/angleMax",
                    )?;
                    continue;
                }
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
            if let Some(inputs) = inputs {
                switch_inputs(hal, inputs);
            }
        }
        Ok(())
    }
}

impl ZFirst {
    fn render(&self, text: &mut String) -> io::Result<()> {
        require(
            self.latch_target_mm_s.is_none()
                || (self.xy_latch_target_mm_s.is_none() && self.z_latch_target_mm_s.is_none()),
            "请勿混用通用和分轴二次触发目标",
        )?;
        for (key, proposed) in [
            ("XY_SEARCH_TARGET_MM_S", self.xy_target_mm_s),
            ("Z_SEARCH_TARGET_MM_S", self.z_target_mm_s),
            ("LATCH_TARGET_MM_S", self.latch_target_mm_s),
            ("XY_LATCH_TARGET_MM_S", self.xy_latch_target_mm_s),
            ("Z_LATCH_TARGET_MM_S", self.z_latch_target_mm_s),
            ("XY_RETREAT_MM", self.xy_retreat_mm),
            ("Z_RETREAT_MM", self.z_retreat_mm),
            ("XY_RETREAT_MM_S", self.xy_retreat_mm_s),
            ("Z_RETREAT_MM_S", self.z_retreat_mm_s),
        ] {
            if let Some(speed) = proposed {
                require(speed.is_finite() && speed > 0.0, "回零或退让目标必须大于零")?;
                *text = ini::set(text, SECTION, key, &speed.to_string())?;
            }
        }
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
        // Match the existing Z search and velocity cap without raising either on activation.
        if let Some(fixture) = &self.orbit_50_fixture {
            require(
                fixture == "plastic-x180-y125-z-15-v1"
                    && ini::get(text, SECTION, "MANUAL_HOMING") == Some("BC")
                    && wrapped_c(text, 'C')
                    && self.xy_search_mm_s == 10.0
                    && matches!(self.z_search_mm_s, 3.5 | 10.0),
                "Orbit 50 需要已核实的假刀方案、手动 BC、连续 C 轴、XY 首寻 10 及 Z 首寻 3.5 或 10 mm/s",
            )?;
            *text = ini::set(text, SECTION, "ORBIT_50_FIXTURE", fixture)?;
        } else {
            require(
                self.xy_search_mm_s > self.z_search_mm_s
                    && self.xy_search_mm_s <= 15.0
                    && self.z_search_mm_s > 0.5
                    && self.z_search_mm_s <= 5.0,
                "寻零速度应满足 0.5 < Z ≤ 5 且 Z < XY ≤ 15 mm/s",
            )?;
        }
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
            if self.orbit_50_fixture.is_some() {
                let (span, low, high, max_speed) = [
                    (210.0, 0.0, 200.0, 15.0),
                    (250.0, 0.0, 240.0, 15.0),
                    (
                        50.0,
                        -40.0,
                        0.0,
                        if self.z_search_mm_s == 3.5 { 5.0 } else { 10.0 },
                    ),
                ][index];
                require(
                    (travel, min, max, acceleration) == (span, low, high, 500.0)
                        && number(text, &joint, "MAX_VELOCITY")? == max_speed,
                    "Orbit 50 行程、软限位、速度上限或加速度与验收方案不符",
                )?;
            }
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

fn switch_inputs(hal: &mut String, inputs: &LimitInputs) {
    hal.push_str("loadrt debounce cfg=6\nsetp debounce.0.delay 5\naddf debounce.0 servo-thread\n");
    for (joint, (axis, neg, pos)) in inputs.axes().into_iter().enumerate() {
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
