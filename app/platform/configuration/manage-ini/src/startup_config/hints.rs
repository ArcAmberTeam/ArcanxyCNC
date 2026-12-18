//! Completion metadata follows the same axis/motor split as the settings writer.
use super::motor_field;
use crate::axis_parameters::FIELDS;

#[derive(Clone, Copy)]
pub(crate) struct Hint {
    pub key: &'static str,
    pub detail: &'static str,
    value: &'static str,
}

impl Hint {
    pub fn snippet(self) -> String {
        format!("\"{}\": {}", self.key, self.value)
    }
}

fn hint(key: &'static str, detail: &'static str, value: &'static str) -> Hint {
    Hint { key, detail, value }
}

pub(crate) fn fields(name: &str, installed: bool) -> Vec<Hint> {
    if installed {
        return vec![
            hint("ini", "机床 INI 路径", "\"\""),
            hint("startup_timeout", "启动超时 · 秒", "60"),
            hint("shutdown_timeout", "停机超时 · 秒", "30"),
            hint("cam", "CAM 通信配置", "{}"),
        ];
    }
    match name {
        "launcher.json" => {
            return vec![
                hint("selected_axis_count", "轴方案 · 3 / 4 / 5", "3"),
                hint("schema_version", "配置格式版本 · 1", "1"),
                hint(
                    "mode",
                    "setup 离线配置 / jog 低速长按点动 / ready 已验收可回零",
                    "\"setup\"",
                ),
                hint(
                    "verification",
                    "现场验收 · 仅填写已实测的项目",
                    r#"{"safety_chain":false,"switch_inputs":false,"drive_wiring_and_scale":false,"motor_mapping":false,"motor_directions":false,"homing_speeds":false}"#,
                ),
                hint(
                    "safety_chain",
                    "已验证独立硬件急停、主轴隔离与 Z 防坠",
                    "false",
                ),
                hint("switch_inputs", "已逐一核实六个限位的输入和极性", "false"),
                hint(
                    "drive_wiring_and_scale",
                    "已核实驱动接线、脉冲时序及各轴当量",
                    "false",
                ),
                hint("motor_mapping", "已逐轴点动核实通道和实际距离", "false"),
                hint("motor_directions", "已逐轴核实正负方向", "false"),
                hint("homing_speeds", "已核实行程、寻零速度和制动余量", "false"),
                hint("profiles", "轴方案与生成文件", "{}"),
                hint("axis_files", "各轴 JSON 路径", "{}"),
                hint("motors", "电机参数文件", "\"motors.json\""),
                hint("mesa", "控制卡参数文件", "\"mesa.json\""),
                hint("estop", "急停按钮配置文件", "\"estop.json\""),
                hint(
                    "Manual-homing",
                    "方案内手动回零轴 · XYZBC 用 B、C，XYZC 用 C",
                    r#"["B", "C"]"#,
                ),
                hint(
                    "jog_mm_s",
                    "五轴点动目标 · 受调试和轴上限约束",
                    r#"{"xy": 15, "z": 5}"#,
                ),
                hint(
                    "zhulong_z_first",
                    "烛龙 V2 · Z 正向完成后 XY 负向同时回零",
                    r#"{"xy_target_mm_s": 35, "z_target_mm_s": 10, "xy_latch_target_mm_s": 10, "z_latch_target_mm_s": 3, "xy_search_mm_s": 2, "z_search_mm_s": 1}"#,
                ),
                hint(
                    "xy_target_mm_s",
                    "XY 首次寻零目标 · mm/s，仅记录，不控制运动",
                    "35",
                ),
                hint(
                    "z_target_mm_s",
                    "Z 首次向上寻零目标 · mm/s，仅记录，不控制运动",
                    "10",
                ),
                hint("xy_latch_target_mm_s", "XY 二次触发 mm/s · 目标值", "10"),
                hint("z_latch_target_mm_s", "Z 二次触发 mm/s · 目标值", "3"),
                hint("xy_retreat_mm", "XY 限位退让 mm · 目标值", "20"),
                hint("z_retreat_mm", "Z 限位退让 mm · 目标值", "10"),
                hint("xy_retreat_mm_s", "XY 限位退让 mm/s · 目标值", "10"),
                hint("z_retreat_mm_s", "Z 限位退让 mm/s · 目标值", "5"),
                hint(
                    "latch_target_mm_s",
                    "XYZ 二次触发目标 · mm/s，仅记录，不控制运动",
                    "3",
                ),
                hint(
                    "xy_search_mm_s",
                    "XY 首次寻零调试速度 · mm/s，需满足制动余量",
                    "2",
                ),
                hint(
                    "orbit_50_fixture",
                    "仅限已验收假刀工装 · Z 首寻/上限 3.5/5 或 10/10 mm/s · X180 Y125 Z-15 后转位",
                    r#""plastic-x180-y125-z-15-v1""#,
                ),
                hint("z_search_mm_s", "Z 向上寻零调试速度 · mm/s", "1"),
                hint("axes", "轴顺序 · XYZ / XYZC / XYZBC", "\"\""),
                hint("ini", "该方案生成的 INI 路径", "\"\""),
                hint("hal", "该方案生成的 HAL 路径", "\"\""),
            ]
        }
        "estop.json" => {
            return vec![
                hint(
                    "external_enabled",
                    "启用外置急停 · false 时仅使用屏幕软件急停",
                    "false",
                ),
                hint(
                    "connection",
                    "接入位置 · mesa 控制卡 / main_disconnect 独立总闸",
                    r#""mesa""#,
                ),
                hint(
                    "self_locking",
                    "按钮机械自锁 · true 自锁 / false 瞬时，软件均需手动复位",
                    "true",
                ),
                hint(
                    "button_type",
                    "触点 · normally_open 按下导通 / normally_closed 按下断开",
                    r#""normally_open""#,
                ),
                hint(
                    "mesa",
                    "仅 Mesa 模式使用，启用前确认输入电平",
                    r#"{"gpio": 32, "closed_level": null}"#,
                ),
                hint(
                    "gpio",
                    "空闲输入 GPIO 编号 · 25–30、32、33，32 为编码器 2 B",
                    "32",
                ),
                hint(
                    "closed_level",
                    "触点闭合时实测 GPIO.in · high / low，未核验填 null",
                    "null",
                ),
            ]
        }
        "mesa.json" => {
            return vec![
                hint("model", "控制卡型号 · 7i92 或 null", "null"),
                hint(
                    "address",
                    "控制卡 IPv4 地址 · 烛龙 V2 示例 10.10.10.10，未配置填 null",
                    "null",
                ),
                hint("stepgens", "步进通道数量 · 1 至 6 或 null", "null"),
                hint(
                    "limit_inputs",
                    "烛龙 V2 · 六个限位 GPIO，不能与已启用的急停共用",
                    r#"{"x_neg":20,"x_pos":23,"y_neg":21,"y_pos":24,"z_neg":31,"z_pos":22}"#,
                ),
                hint("x_neg", "X 负限位及回零 · GPIO 20–33", "20"),
                hint("x_pos", "X 正限位 · GPIO 20–33", "23"),
                hint("y_neg", "Y 负限位及回零 · GPIO 20–33", "21"),
                hint("y_pos", "Y 正限位 · GPIO 20–33", "24"),
                hint("z_neg", "Z 负限位 · GPIO 20–33，31 为编码器 2 A", "31"),
                hint("z_pos", "Z 正限位及回零 · GPIO 20–33，默认 22", "22"),
            ]
        }
        _ => {}
    }
    let motors = name == "motors.json";
    let rotary = matches!(name, "axes/B.json" | "axes/C.json");
    FIELDS
        .iter()
        .copied()
        .chain(["drive"])
        .chain((name == "axes/C.json").then_some("wrappedRotary"))
        .filter_map(|key| {
            if motor_field(key) != motors {
                return None;
            }
            let detail = match key {
                "wrappedRotary" => {
                    return Some(hint(
                        key,
                        "五轴 C · 0 保留限位，1 连续旋转并手动回零，需移除行程和上下限",
                        "\"0\"",
                    ));
                }
                "min" if rotary => "软限位下限 · °",
                "max" if rotary => "软限位上限 · °",
                "min" => "软限位下限 · mm",
                "max" => "软限位上限 · mm",
                "maxFeed" if rotary => "轴上限 · °/min，已回零普通点动最高 300，手动回零最高 30",
                "maxFeed" => "最大速度 · mm/min，大于零",
                "acceleration" if rotary => "最大加速度 · °/s²，大于零",
                "acceleration" => "最大加速度 · mm/s²，大于零",
                "homeSequence" => "回零顺序 · 整数",
                "homeOffset" if rotary => "回零偏移 · °",
                "homeOffset" => "回零偏移 · mm",
                "estimatedTravel" if rotary => "暂定行程 · °",
                "estimatedTravel" => "暂定行程 · mm",
                "measuredTravel" if rotary => "实测行程 · °",
                "measuredTravel" => "实测行程 · mm",
                "angleMin" if rotary => "机械转角下限 · °",
                "angleMax" if rotary => "机械转角上限 · °",
                "mechanicalZero" if rotary => "机械零位 · °",
                "drive" => "驱动通道 · 从 0 开始，同一方案不可重复",
                "scale" => "脉冲当量 · 脉冲/mm 或脉冲/°",
                "direction" => "方向 · positive / negative",
                "ratio" => "旋转轴传动比 · 电机转/转台转",
                _ => return None,
            };
            Some(hint(key, detail, "\"\""))
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn completion_matches_profile_fields_and_units() {
        let linear = fields("axes/X.json", false);
        let rotary = fields("axes/B.json", false);
        let motor = fields("motors.json", false);
        assert!(fields("axes/C.json", false)
            .iter()
            .any(|h| h.key == "wrappedRotary"));
        assert!(!rotary
            .iter()
            .chain(&linear)
            .chain(&motor)
            .any(|h| h.key == "wrappedRotary"));
        assert!(!linear.iter().any(|h| h.key == "angleMin"));
        assert!(rotary.iter().any(|h| h.key == "angleMin"));
        for (list, unit) in [(&linear, "mm/min"), (&rotary, "°/min")] {
            assert!(list
                .iter()
                .any(|h| h.key == "maxFeed" && h.detail.contains(unit)));
            assert!(list.iter().all(|h| !motor_field(h.key)));
        }
        for key in FIELDS.iter().copied().chain(["drive"]) {
            assert!(rotary.iter().chain(&motor).any(|h| h.key == key));
        }
        for item in motor.iter().chain(&rotary).chain(&linear) {
            serde_json::from_str::<serde_json::Value>(&format!("{{{}}}", item.snippet())).unwrap();
        }
    }
}
