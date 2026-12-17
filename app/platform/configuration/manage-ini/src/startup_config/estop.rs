//! The screen always controls the software stop. A disconnect has no GPIO feedback.
use super::require;
use crate::ini;
use serde::{Deserialize, Serialize};
use std::io;

pub(super) const FILE: &str = "estop.json";

#[derive(Serialize, Deserialize, Clone, Copy, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
enum Connection {
    Mesa,
    MainDisconnect,
}

#[derive(Serialize, Deserialize, Clone, Copy, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
enum Contact {
    NormallyOpen,
    NormallyClosed,
}

#[derive(Serialize, Deserialize, Clone, Copy, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
enum Level {
    High,
    Low,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    gpio: u8,
    closed_level: Option<Level>,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct EStop {
    external_enabled: bool,
    connection: Option<Connection>,
    self_locking: Option<bool>,
    button_type: Option<Contact>,
    mesa: Option<Input>,
}

//--------//
// BEGIN: EmergencyStop
impl EStop {
    pub(super) fn uses_gpio(&self) -> bool {
        self.external_enabled && self.connection == Some(Connection::Mesa)
    }

    pub(super) fn active_gpio(&self) -> Option<u8> {
        if self.uses_gpio() {
            self.mesa.as_ref().map(|input| input.gpio)
        } else {
            None
        }
    }

    pub(super) fn render(
        &self,
        text: &mut String,
        hal: &mut String,
        ready: bool,
    ) -> io::Result<()> {
        const SECTION: &str = "BETTERCNC_ESTOP";
        *text = ini::set(
            text,
            SECTION,
            "EXTERNAL_ENABLED",
            if self.external_enabled { "YES" } else { "NO" },
        )?;
        if self.external_enabled {
            let locking = self
                .self_locking
                .ok_or_else(|| io::Error::other("请选择急停按钮是否自锁"))?;
            let contact = self
                .button_type
                .ok_or_else(|| io::Error::other("请选择急停触点类型"))?;
            let connection = self
                .connection
                .ok_or_else(|| io::Error::other("请选择急停接入位置"))?;
            *text = ini::set(
                text,
                SECTION,
                "SELF_LOCKING",
                if locking { "YES" } else { "NO" },
            )?;
            *text = ini::set(
                text,
                SECTION,
                "BUTTON_TYPE",
                if contact == Contact::NormallyOpen {
                    "NORMALLY_OPEN"
                } else {
                    "NORMALLY_CLOSED"
                },
            )?;
            if connection == Connection::Mesa {
                let input = self
                    .mesa
                    .as_ref()
                    .ok_or_else(|| io::Error::other("请配置急停 GPIO 和闭合电平"))?;
                let gpio = input.gpio;
                require(
                    matches!(gpio,25..=30 | 32..=33),
                    "请选择未占用的烛龙输入，禁止复用限位和驱动引脚",
                )?;
                let level = input
                    .closed_level
                    .ok_or_else(|| io::Error::other("请填写实测的触点闭合电平 high 或 low"))?;
                let active_high = (contact == Contact::NormallyOpen) == (level == Level::High);
                let pin = if active_high { "in" } else { "in_not" };
                *text = ini::set(text, SECTION, "CONNECTION", "MESA")?;
                *text = ini::set(text, SECTION, "MESA_GPIO", &gpio.to_string())?;
                *text = ini::set(
                    text,
                    SECTION,
                    "ACTIVE_LEVEL",
                    if active_high { "HIGH" } else { "LOW" },
                )?;
                if ready {
                    // Never reset on release, even with a mechanically latching button.
                    hal.push_str(&format!(
                        "loadrt estop_latch count=1\naddf estop-latch.0 servo-thread\n\
                         net external-stop hm2_7i92.0.gpio.{gpio:03}.{pin} => estop-latch.0.fault-in\n\
                         net software-enable iocontrol.0.user-enable-out => estop-latch.0.ok-in\n\
                         net stop-reset iocontrol.0.user-request-enable => estop-latch.0.reset\n\
                         net combined-enable estop-latch.0.ok-out => iocontrol.0.emc-enable-in\n"
                    ));
                } else {
                    hal.push_str("# External stop input unavailable. No enable path.\n");
                }
                return Ok(());
            }
            *text = ini::set(text, SECTION, "CONNECTION", "MAIN_DISCONNECT")?;
        }
        if ready {
            hal.push_str(
                "net software-estop iocontrol.0.user-enable-out => iocontrol.0.emc-enable-in\n",
            );
        }
        Ok(())
    }
}
// END: EmergencyStop
//--------//
