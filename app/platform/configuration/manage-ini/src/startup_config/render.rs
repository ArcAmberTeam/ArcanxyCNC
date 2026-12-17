//! Produce deterministic commissioning files. No HAL command is executed here.
use super::{motor_field, require, Mesa, Settings};
use crate::{
    axis_parameters::{self, Values},
    ini,
};
use std::{collections::BTreeSet, io};

pub(super) struct Rendered {
    pub ini: String,
    pub hal: String,
    pub values: Values,
}

impl Mesa {
    fn header(
        &self,
        values: &mut Values,
        switches: bool,
        inactive: bool,
        running: bool,
    ) -> io::Result<String> {
        let mut hal = String::from(if running {
            "# Open loop. Step generator feedback does not measure shaft motion.\n"
        } else {
            "# Commissioning only. No motor enable or command connections.\n"
        });
        if let Some(model) = &self.model {
            require(model == "7i92", "当前机床模板仅支持 Mesa 7i92")?;
            values.insert("mesa.model".into(), model.clone());
        }
        if let Some(ip) = self.address {
            require(
                !ip.is_unspecified()
                    && !ip.is_loopback()
                    && !ip.is_multicast()
                    && !ip.is_broadcast()
                    && ip.octets()[0] != 0
                    && ip.octets()[0] < 240,
                "Mesa 需要有效的单播 IPv4 地址",
            )?;
            values.insert("mesa.address".into(), ip.to_string());
        }
        if let Some(n) = self.stepgens {
            require((1..=6).contains(&n), "步进通道数量应为 1 到 6")?;
            values.insert("mesa.stepgens".into(), n.to_string());
        }
        if inactive {
            hal.push_str("# This inactive profile needs more step generators.\n");
        } else if let (Some(_), Some(ip), Some(n)) = (&self.model, self.address, self.stepgens) {
            let encoders = if running {
                " num_encoders=0 num_pwmgens=0"
            } else if switches {
                " num_encoders=0"
            } else {
                ""
            };
            hal.push_str(&format!(
                "loadrt hostmot2\nloadrt hm2_eth board_ip=\"{ip}\" config=\"num_stepgens={n}{encoders}\"\n"
            ));
        } else {
            hal.push_str("# Mesa model, board address or channel count is not configured.\n");
        }
        Ok(hal)
    }
}

//--------//
// BEGIN: CommissioningRenderer
impl Settings {
    pub(super) fn render(&self, count: u8) -> io::Result<Rendered> {
        let profile = self
            .launcher
            .profiles
            .get(&count)
            .ok_or_else(|| io::Error::other("无效轴方案"))?;
        let layout = &profile.axes;
        let mut text = format!(
            "[KINS]\nJOINTS = {count}\nKINEMATICS = trivkins coordinates={layout}\n\n\
             [TRAJ]\nCOORDINATES = {layout}\nLINEAR_UNITS = mm\nANGULAR_UNITS = degree\n\n\
             [DISPLAY]\nDISPLAY = betterlinuxcnc\nGEOMETRY = {layout}\n\n\
             [HAL]\nHALFILE = axis-{count}.hal\n\n\
             [BETTERCNC_HOMING]\nMOTOR_MAPPING_VERIFIED = NO\nMOTOR_DIRECTIONS_VERIFIED = NO\n"
        );
        let mut changes = Values::new();
        let mut fields = Values::new();
        // A smaller card selected for XYZ must not activate or invalidate the five-axis preset.
        let inactive = count != self.launcher.selected_axis_count
            && self.mesa.stepgens.is_some_and(|n| n < count);
        let ready = !inactive
            && self.mesa.model.is_some()
            && self.mesa.address.is_some()
            && self.mesa.stepgens.is_some();
        let switches = profile.zhulong_z_first.is_some() || self.estop.uses_gpio();
        self.mesa.limit_inputs.validate(self.estop.active_gpio())?;
        require(
            !self.estop.uses_gpio() || ready || inactive,
            "启用 Mesa 外置急停前，请先配置控制卡型号、地址和通道数量",
        )?;
        let running = self.running(count, ready)?;
        let mut hal = self.mesa.header(&mut fields, switches, inactive, running)?;
        let mut used = BTreeSet::new();
        for (joint, letter) in layout.chars().enumerate() {
            let axis = letter.to_string();
            let kind = if "XYZ".contains(letter) {
                "LINEAR"
            } else {
                "ANGULAR"
            };
            text.push_str(&format!(
                "\n[AXIS_{letter}]\n\n[JOINT_{joint}]\nTYPE = {kind}\n"
            ));
            let config = &self.axes[&axis][&count];
            require(
                config.contains_key("maxFeed") && config.contains_key("acceleration"),
                "每个轴都需设置最大速度和加速度",
            )?;
            let motor = &self.motors[&count][&axis];
            for (name, raw) in config.iter().chain(motor) {
                require(
                    !name.contains('.')
                        && !raw.is_empty()
                        && raw.len() <= 64
                        && motor_field(name) == motor.contains_key(name)
                        && !(config.contains_key(name) && motor.contains_key(name)),
                    "轴或电机参数格式无效",
                )?;
                if name == "wrappedRotary" {
                    require(
                        layout == "XYZBC" && letter == 'C' && matches!(raw.as_str(), "0" | "1"),
                        "仅五轴方案的 C 轴可设置 wrappedRotary，取值为 0 或 1",
                    )?;
                    if raw == "1" {
                        require(
                            profile.zhulong_z_first.is_some(),
                            "连续旋转需要五轴分阶段手动回零方案",
                        )?;
                        text = ini::set(&text, "AXIS_C", "TYPE", "ANGULAR")?;
                        text = ini::set(&text, "AXIS_C", "WRAPPED_ROTARY", "1")?;
                    }
                    fields.insert("C.wrappedRotary".into(), raw.clone());
                    continue;
                }
                if name == "direction" {
                    require(
                        matches!(raw.as_str(), "positive" | "negative"),
                        "方向值无效",
                    )?;
                    if !motor.contains_key("scale") {
                        fields.insert(format!("{letter}.direction"), raw.clone());
                        continue;
                    }
                }
                if name != "drive" {
                    changes.insert(format!("{letter}.{name}"), raw.clone());
                }
            }
            if let Some(raw) = motor.get("drive") {
                let drive = raw
                    .parse::<u8>()
                    .map_err(|_| io::Error::other("驱动通道需要非负整数"))?;
                require(
                    drive < 6
                        && (inactive || drive < self.mesa.stepgens.unwrap_or(6))
                        && used.insert(drive),
                    "驱动通道超出范围或重复",
                )?;
                fields.insert(format!("{letter}.drive"), drive.to_string());
            }
        }
        text = axis_parameters::edit(&text, count, &changes)?;
        if ready && switches {
            if profile.zhulong_z_first.is_none() {
                text.push_str("\n[EMCMOT]\nEMCMOT = motmod\nSERVO_PERIOD = 1000000\n");
            }
            hal.push_str("\nloadrt [KINS]KINEMATICS\n\
                loadrt [EMCMOT]EMCMOT servo_period_nsec=[EMCMOT]SERVO_PERIOD num_joints=[KINS]JOINTS\n\
                addf hm2_7i92.0.read servo-thread\n");
            hal.push_str(if running && self.launcher.mode == "ready" {
                "setp motion.homing-inhibit false\n"
            } else {
                "setp motion.homing-inhibit true\n"
            });
        }
        self.estop.render(&mut text, &mut hal, ready)?;
        profile.homing(
            &mut text,
            &mut hal,
            ready.then_some(&self.mesa.limit_inputs),
        )?;
        if ready && switches {
            hal.push_str(
                "addf motion-command-handler servo-thread\naddf motion-controller servo-thread\n",
            );
        }
        fields.extend(axis_parameters::values(&text, count)?);
        if running {
            self.prepare_runtime(&mut text)?;
            if self.launcher.mode == "ready"
                && ini::get(&text, "BETTERCNC_HOMING", "ORBIT_50_FIXTURE").is_some()
            {
                hal.push_str("setp joint.2.orbit-50-fixture true\n");
            }
            hal.push_str(
                "setp hm2_7i92.0.watchdog.timeout_ns 5000000\n\
                net mesa-link-fault hm2_7i92.0.packet-error\n",
            );
        }
        for (joint, letter) in layout.chars().enumerate() {
            let section = format!("JOINT_{joint}");
            let get = |key| {
                ini::get(&text, &section, key).ok_or_else(|| io::Error::other("缺少关节参数"))
            };
            let speed = get("MAX_VELOCITY")?;
            let acceleration = get("MAX_ACCELERATION")?;
            let scale = ini::get(&text, &section, "STEP_SCALE");
            hal.push_str(&format!(
                "\n# {letter} joint {joint}: maxvel={speed} maxaccel={acceleration} scale={} drive={}\n",
                scale.unwrap_or("unset"),
                fields.get(&format!("{letter}.drive")).map_or("unset", String::as_str)
            ));
            if inactive {
                continue;
            }
            if let (Some(model), Some(_), Some(_), Some(channel), Some(scale)) = (
                &self.mesa.model,
                self.mesa.address,
                self.mesa.stepgens,
                fields.get(&format!("{letter}.drive")),
                scale,
            ) {
                let channel = channel.parse::<u8>().map_err(io::Error::other)?;
                let pin = format!("hm2_{model}.0.stepgen.{channel:02}");
                hal.push_str(&format!("setp {pin}.position-scale {scale}\n"));
                if running {
                    super::runtime::connect(&mut hal, joint, &pin, speed, acceleration)?;
                } else {
                    hal.push_str(&format!(
                        "setp {pin}.maxvel {speed}\nsetp {pin}.maxaccel {acceleration}\n"
                    ));
                }
            }
        }
        if running {
            hal.push_str("addf hm2_7i92.0.write servo-thread\n");
        }
        Ok(Rendered {
            ini: text,
            hal,
            values: fields,
        })
    }
}
// END: CommissioningRenderer
//--------//
