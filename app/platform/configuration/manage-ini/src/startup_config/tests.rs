use super::*;
use std::path::PathBuf;

fn defaults() -> Settings {
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../../startup-configuration");
    let bytes = |name: &str| fs::read(root.join(name)).unwrap();
    let launcher: Launcher = serde_json::from_slice(&bytes("launcher.json")).unwrap();
    launcher.validate().unwrap();
    Settings {
        axes: launcher
            .axis_files
            .iter()
            .map(|(key, path)| (key.clone(), serde_json::from_slice(&bytes(path)).unwrap()))
            .collect(),
        motors: serde_json::from_slice(&bytes(&launcher.motors)).unwrap(),
        mesa: serde_json::from_slice(&bytes(&launcher.mesa)).unwrap(),
        estop: serde_json::from_slice(&bytes(&launcher.estop)).unwrap(),
        launcher,
    }
}

fn changes(entries: &[(&str, &str)]) -> Values {
    entries
        .iter()
        .map(|(key, value)| (key.to_string(), value.to_string()))
        .collect()
}

#[test]
fn checkout_contains_every_reference_and_generates_only_offline_defaults() {
    let settings = defaults();
    settings.validate_layout().unwrap();
    for (count, layout) in LAYOUTS {
        let result = settings.render(count).unwrap();
        assert_eq!(result.values["axes"], layout);
        assert_eq!(
            result.values["X.maxFeed"],
            if count == 5 { "120" } else { "300" }
        );
        assert!(result.ini.contains("MOTOR_DIRECTIONS_VERIFIED = NO"));
        assert!(result
            .hal
            .lines()
            .all(|s| s.is_empty() || s.starts_with('#')));
    }
}

#[test]
fn drive_changes_render_from_json_without_crossing_profiles() {
    let mut settings = defaults();
    let other = settings.render(4).unwrap().ini;
    let revision = settings.revision().unwrap();
    settings
        .change(
            3,
            changes(&[
                ("X.maxFeed", "180"),
                ("X.acceleration", "42"),
                ("X.scale", "200"),
                ("X.direction", "negative"),
                ("X.drive", "2"),
                ("mesa.model", "7i92"),
                ("mesa.stepgens", "4"),
                ("mesa.address", "192.0.2.5"),
            ]),
        )
        .unwrap();
    assert_ne!(settings.revision().unwrap(), revision);
    assert_eq!(settings.render(4).unwrap().ini, other);
    let output = settings.render(3).unwrap();
    assert!(output.ini.contains("STEP_SCALE = -200"));
    assert!(output.ini.contains("MAX_VELOCITY = 3\n"));
    assert!(output
        .hal
        .contains("setp hm2_7i92.0.stepgen.02.position-scale -200\n"));
    assert!(output
        .hal
        .contains("setp hm2_7i92.0.stepgen.02.maxaccel 42\n"));
    assert!(output.hal.contains("board_ip=\"192.0.2.5\""));
    assert!(!output.hal.contains(".enable"));
    let stale = Request::Save {
        count: 3,
        revision,
        changes: Values::new(),
    };
    assert!(settings.request(stale, Path::new("/unused")).is_err());
}

#[test]
fn reject_invalid_layouts_channels_numbers_and_commands() {
    for input in [
        changes(&[("X.maxFeed", "inf")]),
        changes(&[("X.drive", "1"), ("Y.drive", "1")]),
        changes(&[("X.drive", "6")]),
        changes(&[("X.min", "1"), ("X.max", "0")]),
        changes(&[("Y.scale", "2\nloadrt bad")]),
        changes(&[("mesa.model", "7i92\nstart")]),
        changes(&[("mesa.address", "127.0.0.1")]),
        changes(&[("X.direction", "-1")]),
        changes(&[("X.joint", "1")]),
        changes(&[("C.scale", "12")]),
    ] {
        let mut settings = defaults();
        assert!(settings
            .change(3, input)
            .and_then(|_| settings.render(3))
            .is_err());
    }
    let mut settings = defaults();
    settings.launcher.mesa = "../mesa.json".into();
    assert!(settings.launcher.validate().is_err());
    let mut settings = defaults();
    settings.launcher.profiles.get_mut(&5).unwrap().hal = "/tmp/test.hal".into();
    assert!(settings.launcher.validate().is_err());
}

#[test]
fn z_first_plan_is_inhibited_and_keeps_both_limits_per_joint() {
    let mut settings = defaults();
    settings
        .change(
            5,
            changes(&[
                ("mesa.model", "7i92"),
                ("mesa.address", "192.0.2.7"),
                ("mesa.stepgens", "5"),
            ]),
        )
        .unwrap();
    for (index, axis) in "XYZBC".chars().enumerate() {
        let key = format!("{axis}.scale");
        settings
            .change(5, changes(&[(&key, &(100 + index).to_string())]))
            .unwrap();
    }
    let result = settings.render(5).unwrap();
    for (index, axis) in "XYZBC".chars().enumerate() {
        assert_eq!(result.values[&format!("{axis}.drive")], index.to_string());
        assert!(result.hal.contains(&format!(
            "stepgen.{index:02}.position-scale {}\n",
            100 + index
        )));
    }
    let get = |section: &str, key: &str| crate::ini::get(&result.ini, section, key).unwrap();
    assert_eq!(get("BETTERCNC_HOMING", "MANUAL_HOMING"), "BC");
    assert_eq!(get("BETTERCNC_HOMING", "XY_SEARCH_TARGET_MM_S"), "35");
    assert_eq!(get("BETTERCNC_HOMING", "Z_SEARCH_TARGET_MM_S"), "10");
    assert_eq!(get("BETTERCNC_HOMING", "XY_LATCH_TARGET_MM_S"), "10");
    assert_eq!(get("BETTERCNC_HOMING", "Z_LATCH_TARGET_MM_S"), "3");
    assert_eq!(get("BETTERCNC_HOMING", "XY_RETREAT_MM"), "20");
    assert_eq!(get("BETTERCNC_HOMING", "Z_RETREAT_MM"), "10");
    assert_eq!(get("BETTERCNC_HOMING", "XY_RETREAT_MM_S"), "10");
    assert_eq!(get("BETTERCNC_HOMING", "Z_RETREAT_MM_S"), "5");
    assert_eq!(get("BETTERCNC_HOMING", "HOMING_SPEEDS_VERIFIED"), "NO");
    for (i, seq, offset, search, latch, min, max) in [
        (0, "2", "-5", "-2", "-0.5", "0", "200"),
        (1, "2", "-5", "-2", "-0.5", "0", "240"),
        (2, "1", "5", "1", "0.5", "-40", "0"),
        (3, "101", "0", "0", "0", "-90", "90"),
        (4, "101", "0", "0", "0", "-90", "90"),
    ] {
        let s = format!("JOINT_{i}");
        for (key, expected) in [
            ("HOME_SEQUENCE", seq),
            ("HOME_OFFSET", offset),
            ("HOME_SEARCH_VEL", search),
            ("HOME_LATCH_VEL", latch),
            ("MIN_LIMIT", min),
            ("MAX_LIMIT", max),
            ("HOME", "0"),
        ] {
            assert_eq!(get(&s, key), expected);
        }
    }
    assert!(result.hal.contains("num_encoders=0"));
    assert!(result.hal.contains("motion.homing-inhibit true"));
    assert!(!result.hal.contains(".enable"));
    for (channel, pin) in [20, 23, 21, 24, 31, 22].iter().enumerate() {
        assert!(result
            .hal
            .contains(&format!("gpio.{pin:03}.in => debounce.0.{channel}.in")));
    }
    assert_eq!(result.hal.matches(".home-sw-in").count(), 3);
    for (j, side) in [(0, "neg"), (1, "neg"), (2, "pos")] {
        assert!(result
            .hal
            .contains(&format!("joint.{j}.{side}-lim-sw-in joint.{j}.home-sw-in")));
    }
}

fn wrap_c(settings: &mut Settings) {
    settings
        .change(
            5,
            changes(&[
                ("C.wrappedRotary", "1"),
                ("C.measuredTravel", ""),
                ("C.min", ""),
                ("C.max", ""),
                ("C.angleMin", ""),
                ("C.angleMax", ""),
            ]),
        )
        .unwrap();
}

#[test]
fn wrapping_is_opt_in_and_only_changes_five_axis_c_travel() {
    use crate::ini::get;
    let mut settings = defaults();
    let finite = settings.render(5).unwrap();
    let four = settings.render(4).unwrap();
    settings
        .change(5, changes(&[("C.wrappedRotary", "")]))
        .unwrap();
    assert_eq!(settings.render(5).unwrap().ini, finite.ini);
    wrap_c(&mut settings);
    let result = settings.render(5).unwrap();
    assert_eq!(settings.render(4).unwrap().ini, four.ini);
    assert_eq!(result.hal, finite.hal);
    assert_eq!(result.values["C.wrappedRotary"], "1");
    assert_eq!(result.values["C.homing"], "manual");
    assert_eq!(get(&result.ini, "AXIS_C", "WRAPPED_ROTARY"), Some("1"));
    assert_eq!(get(&result.ini, "AXIS_C", "TYPE"), Some("ANGULAR"));
    assert_eq!(get(&result.ini, "JOINT_4", "HOME_SEQUENCE"), Some("101"));
    for key in ["HOME", "HOME_OFFSET", "HOME_SEARCH_VEL", "HOME_LATCH_VEL"] {
        assert_eq!(get(&result.ini, "JOINT_4", key), Some("0"));
    }
    for section in ["AXIS_C", "JOINT_4"] {
        for key in ["MIN_LIMIT", "MAX_LIMIT", "MEASURED_TRAVEL_DEG"] {
            assert_eq!(get(&result.ini, section, key), None);
        }
    }
    for section in ["AXIS_B", "JOINT_3"] {
        assert_eq!(get(&result.ini, section, "MIN_LIMIT"), Some("-90"));
        assert_eq!(get(&result.ini, section, "MAX_LIMIT"), Some("90"));
    }
}

#[test]
fn wrapping_rejects_conflicting_travel_or_invalid_placement() {
    for (count, field, value) in [
        (5, "C.wrappedRotary", "1"),
        (5, "C.wrappedRotary", "true"),
        (4, "C.wrappedRotary", "1"),
        (5, "B.wrappedRotary", "1"),
        (5, "X.wrappedRotary", "1"),
    ] {
        let mut settings = defaults();
        settings.change(count, changes(&[(field, value)])).unwrap();
        assert!(settings.render(count).is_err());
    }
    for field in [
        "measuredTravel",
        "estimatedTravel",
        "min",
        "max",
        "angleMin",
        "angleMax",
    ] {
        let mut settings = defaults();
        wrap_c(&mut settings);
        settings
            .change(5, changes(&[(&format!("C.{field}"), "90")]))
            .unwrap();
        assert!(settings.render(5).is_err());
    }
}

#[test]
fn orbit_fixture_requires_reviewed_envelope_and_retains_inhibit_until_ready() {
    let mut s = with_mesa();
    wrap_c(&mut s);
    let mut plan = json!({"xy_search_mm_s":10,"z_search_mm_s":10});
    let set_plan = |s: &mut Settings, plan: &Value| {
        s.launcher.profiles.get_mut(&5).unwrap().zhulong_z_first =
            Some(serde_json::from_value(plan.clone()).unwrap());
    };
    set_plan(&mut s, &plan);
    assert!(s.render(5).is_err());
    plan["orbit_50_fixture"] = json!("plastic-x180-y125-z-15-v1");
    set_plan(&mut s, &plan);
    assert!(s.render(5).is_err());
    s.change(
        5,
        changes(&[
            ("X.maxFeed", "900"),
            ("Y.maxFeed", "900"),
            ("Z.maxFeed", "600"),
            ("X.acceleration", "500"),
            ("Y.acceleration", "500"),
            ("Z.acceleration", "500"),
            ("B.maxFeed", "300"),
            ("C.maxFeed", "300"),
            ("X.scale", "320"),
            ("Y.scale", "320"),
            ("Z.scale", "320"),
            ("B.scale", "100"),
            ("C.scale", "100"),
        ]),
    )
    .unwrap();
    let setup = s.render(5).unwrap();
    assert!(setup.hal.contains("motion.homing-inhibit true"));
    assert!(!setup.hal.contains("orbit-50-fixture"));
    s.launcher.selected_axis_count = 5;
    s.launcher.mode = "ready".into();
    assert!(s.render(5).is_err());
    let v = &mut s.launcher.verification;
    v.safety_chain = true;
    v.switch_inputs = true;
    v.drive_wiring_and_scale = true;
    v.motor_mapping = true;
    v.motor_directions = true;
    v.homing_speeds = true;
    let output = s.render(5).unwrap();
    assert!(output.hal.contains("setp joint.2.orbit-50-fixture true\n"));
    for (section, key, value) in [
        (
            "BETTERCNC_HOMING",
            "ORBIT_50_FIXTURE",
            "plastic-x180-y125-z-15-v1",
        ),
        ("JOINT_0", "HOME_SEARCH_VEL", "-10"),
        ("JOINT_1", "HOME_SEARCH_VEL", "-10"),
        ("JOINT_2", "HOME_SEARCH_VEL", "10"),
        ("JOINT_2", "HOME_LATCH_VEL", "0.5"),
        ("JOINT_2", "MAX_VELOCITY", "10"),
        ("AXIS_Z", "MAX_VELOCITY", "10"),
        ("BETTERCNC_JOG", "Z_MM_S", "5"),
    ] {
        assert_eq!(crate::ini::get(&output.ini, section, key), Some(value));
    }
    plan["z_search_mm_s"] = json!(11);
    set_plan(&mut s, &plan);
    assert!(s.render(5).is_err());
    plan["z_search_mm_s"] = json!(3.5);
    set_plan(&mut s, &plan);
    assert!(s.render(5).is_err());
    s.change(5, changes(&[("Z.maxFeed", "300")])).unwrap();
    let slow = s.render(5).unwrap();
    assert!(slow.hal.contains("setp joint.2.orbit-50-fixture true\n"));
    for (section, key, value) in [
        ("JOINT_2", "HOME_SEARCH_VEL", "3.5"),
        ("JOINT_2", "HOME_LATCH_VEL", "0.5"),
        ("JOINT_2", "MAX_VELOCITY", "5"),
        ("AXIS_Z", "MAX_VELOCITY", "5"),
    ] {
        assert_eq!(crate::ini::get(&slow.ini, section, key), Some(value));
    }
    plan["z_search_mm_s"] = json!(4);
    set_plan(&mut s, &plan);
    assert!(s.render(5).is_err());
    plan["z_search_mm_s"] = json!(10);
    set_plan(&mut s, &plan);
    assert!(s.render(5).is_err());
    s.change(5, changes(&[("Z.maxFeed", "600")])).unwrap();
    plan["orbit_50_fixture"] = json!("unknown");
    set_plan(&mut s, &plan);
    assert!(s.render(5).is_err());
}

#[test]
fn requested_speed_is_optional_and_never_controls_motion() {
    let mut s = with_mesa();
    let mut plan = json!({"xy_search_mm_s":2, "z_search_mm_s":1});
    for target in [None, Some(20), Some(30)] {
        if let Some(speed) = target {
            plan["xy_target_mm_s"] = json!(speed);
        }
        s.launcher.profiles.get_mut(&5).unwrap().zhulong_z_first =
            Some(serde_json::from_value(plan.clone()).unwrap());
        let output = s.render(5).unwrap();
        assert_eq!(
            output.ini.contains("XY_SEARCH_TARGET_MM_S"),
            target.is_some()
        );
        assert_eq!(
            crate::ini::get(&output.ini, "JOINT_0", "HOME_SEARCH_VEL"),
            Some("-2")
        );
        assert!(output.hal.contains("motion.homing-inhibit true"));
    }
    for invalid in [
        json!({"xy_target_mm_s":0, "xy_search_mm_s":2, "z_search_mm_s":1}),
        json!({"z_target_mm_s":-1, "xy_search_mm_s":2, "z_search_mm_s":1}),
        json!({"xy_retreat_mm":-1, "xy_search_mm_s":2, "z_search_mm_s":1}),
        json!({"xy_latch_target_mm_s":0, "xy_search_mm_s":2, "z_search_mm_s":1}),
        json!({"latch_target_mm_s":0, "xy_search_mm_s":2, "z_search_mm_s":1}),
        json!({"xy_target_mm_s":20, "xy_search_mm_s":20, "z_search_mm_s":1}),
    ] {
        s.launcher.profiles.get_mut(&5).unwrap().zhulong_z_first =
            Some(serde_json::from_value(invalid).unwrap());
        assert!(s.render(5).is_err());
    }
}

#[test]
fn staged_plan_rejects_conflicts_and_preserves_legacy_profiles() {
    let mut settings = defaults();
    for axes in ["", "BB", "BZ", "C", "CB"] {
        settings
            .launcher
            .profiles
            .get_mut(&5)
            .unwrap()
            .manual_homing = axes.chars().collect();
        assert!(settings.render(5).is_err());
    }
    let profile = settings.launcher.profiles.get_mut(&5).unwrap();
    profile.zhulong_z_first = None;
    profile.manual_homing.clear();
    assert!(!settings.render(5).unwrap().ini.contains("MANUAL_HOMING"));
    for (field, value) in [
        ("Z.homeSequence", "2"),
        ("B.homeSequence", "1"),
        ("Z.min", "-45"),
        ("X.max", "201"),
        ("C.angleMax", "120"),
        ("X.acceleration", "1"),
    ] {
        let mut settings = defaults();
        settings.change(5, changes(&[(field, value)])).unwrap();
        assert!(settings.render(5).is_err());
    }
}

#[test]
fn smaller_card_keeps_dormant_five_axis_mapping_without_writing_its_pins() {
    let mut settings = defaults();
    settings
        .change(
            3,
            changes(&[
                ("mesa.model", "7i92"),
                ("mesa.stepgens", "3"),
                ("mesa.address", "192.0.2.4"),
            ]),
        )
        .unwrap();
    let inactive = settings.render(5).unwrap();
    assert_eq!(inactive.values["C.drive"], "4");
    assert!(inactive
        .hal
        .lines()
        .all(|line| line.is_empty() || line.starts_with('#')));
    settings.change(5, Values::new()).unwrap();
    assert!(settings.render(5).is_err());
}

fn with_mesa() -> Settings {
    let mut settings = defaults();
    settings
        .change(
            5,
            changes(&[
                ("mesa.model", "7i92"),
                ("mesa.address", "192.0.2.7"),
                ("mesa.stepgens", "5"),
            ]),
        )
        .unwrap();
    settings
}

#[test]
fn software_stop_and_independent_disconnect_ignore_mesa_and_keep_screen_control() {
    let mut settings = with_mesa();
    assert_eq!(documents::resolve("estop.json"), Some("estop.json"));
    assert!(documents::resolve("../estop.json").is_none());
    let initial = settings.render(5).unwrap();
    assert!(initial.ini.contains("EXTERNAL_ENABLED = NO"));
    assert!(!initial.ini.contains("SELF_LOCKING"));
    assert!(initial
        .hal
        .contains("net software-estop iocontrol.0.user-enable-out => iocontrol.0.emc-enable-in"));
    for policy in [
        json!({"external_enabled":false}),
        json!({"external_enabled":false,"connection":"mesa","mesa":{"gpio":20,"closed_level":null}}),
        json!({"external_enabled":true,"connection":"main_disconnect","button_type":"normally_open","self_locking":true}),
    ] {
        settings.estop = serde_json::from_value(policy).unwrap();
        let rendered = settings.render(5).unwrap();
        assert_eq!(initial.hal, rendered.hal);
        assert!(!rendered.hal.contains("gpio.032"));
        assert!(!rendered.hal.contains("estop-latch"));
    }
    assert!(settings
        .render(5)
        .unwrap()
        .ini
        .contains("CONNECTION = MAIN_DISCONNECT"));
}

#[test]
fn external_fault_requires_a_separate_reset_and_has_one_enable_writer() {
    let mut settings = with_mesa();
    for (contact, closed, pin) in [
        ("normally_open", "low", "in_not"),
        ("normally_open", "high", "in"),
        ("normally_closed", "low", "in"),
        ("normally_closed", "high", "in_not"),
    ] {
        for locking in [true, false] {
            settings.estop = serde_json::from_value(json!({"external_enabled":true,
                "connection":"mesa","self_locking":locking,"button_type":contact,
                "mesa":{"gpio":32,"closed_level":closed}}))
            .unwrap();
            for count in [3, 4, 5] {
                let hal = settings.render(count).unwrap().hal;
                assert_eq!(hal.matches("iocontrol.0.emc-enable-in").count(), 1);
                assert!(hal.contains("num_encoders=0"));
                assert!(hal.contains(&format!("gpio.032.{pin} => estop-latch.0.fault-in")));
                assert!(hal.contains("user-enable-out => estop-latch.0.ok-in"));
                assert!(hal.contains("user-request-enable => estop-latch.0.reset"));
                assert!(hal.contains("estop-latch.0.ok-out => iocontrol.0.emc-enable-in"));
                assert!(
                    hal.find("addf hm2_7i92.0.read").unwrap()
                        < hal.find("addf estop-latch.0").unwrap()
                );
                assert!(
                    hal.find("addf estop-latch.0").unwrap()
                        < hal.find("addf motion-controller").unwrap()
                );
            }
        }
    }
}

#[test]
fn new_z_wiring_keeps_positive_homing_and_preserves_legacy_maps() {
    let mut s = with_mesa();
    let original = s.render(5).unwrap();
    let mut doc = serde_json::to_value(&s.mesa).unwrap();
    assert!(original
        .hal
        .contains("z-neg-raw hm2_7i92.0.gpio.031.in => debounce.0.4.in"));
    assert!(original
        .hal
        .contains("z-pos-raw hm2_7i92.0.gpio.022.in => debounce.0.5.in"));
    assert!(original
        .hal
        .contains("z-pos-limit debounce.0.5.out => joint.2.pos-lim-sw-in joint.2.home-sw-in"));
    assert!(original.ini.contains("SWITCH_INPUTS_VERIFIED = NO"));

    // An upgrade must not reinterpret a previously commissioned machine's wiring.
    doc["limit_inputs"]["z_neg"] = json!(22);
    doc["limit_inputs"]["z_pos"] = json!(31);
    s.mesa = serde_json::from_value(doc.clone()).unwrap();
    let prior = s.render(5).unwrap();
    assert!(prior
        .hal
        .contains("z-neg-raw hm2_7i92.0.gpio.022.in => debounce.0.4.in"));
    assert!(prior
        .hal
        .contains("z-pos-raw hm2_7i92.0.gpio.031.in => debounce.0.5.in"));
    assert_eq!(original.ini, prior.ini);
    let mut legacy = doc.clone();
    legacy.as_object_mut().unwrap().remove("limit_inputs");
    s.mesa = serde_json::from_value(legacy.clone()).unwrap();
    assert_eq!(prior.hal, s.render(5).unwrap().hal);
}

#[test]
fn limit_map_edits_keep_the_home_side_and_reject_conflicts() {
    let mut s = with_mesa();
    let mut doc = serde_json::to_value(&s.mesa).unwrap();
    let mut legacy = doc.clone();
    legacy.as_object_mut().unwrap().remove("limit_inputs");
    doc["limit_inputs"]["z_pos"] = json!(33);
    s.mesa = serde_json::from_value(doc.clone()).unwrap();
    let edited = s.render(5).unwrap();
    assert!(edited
        .hal
        .contains("z-pos-raw hm2_7i92.0.gpio.033.in => debounce.0.5.in"));
    assert!(edited
        .hal
        .contains("joint.2.pos-lim-sw-in joint.2.home-sw-in"));
    assert!(!edited.hal.contains("gpio.022"));
    assert!(edited.ini.contains("SWITCH_INPUTS_VERIFIED = NO"));
    assert!(s
        .document(
            documents::Edit::SaveJson {
                target: "mesa.json".into(),
                revision: s.revision().unwrap(),
                content: legacy.to_string(),
            },
            Path::new("/unused")
        )
        .is_err());
    assert!(s.render(5).unwrap().hal.contains("gpio.033"));
    for value in [19, 20, 31, 34] {
        doc["limit_inputs"]["z_pos"] = json!(value);
        let mut invalid = defaults();
        invalid.mesa = serde_json::from_value(doc.clone()).unwrap();
        invalid.mesa.address = None;
        assert!(invalid.render(5).is_err());
    }
    doc["limit_inputs"].as_object_mut().unwrap().remove("y_pos");
    assert!(serde_json::from_value::<Mesa>(doc).is_err());
    s.estop = serde_json::from_value(json!({"external_enabled":true,"connection":"mesa",
        "self_locking":true,"button_type":"normally_open","mesa":{"gpio":33,"closed_level":"low"}}))
    .unwrap();
    assert!(s.render(5).is_err());
}

#[test]
fn external_stop_never_silently_falls_back_to_software() {
    let mut settings = with_mesa();
    let mut policy = json!({"external_enabled":true,"connection":"mesa",
        "self_locking":true,"button_type":"normally_open","mesa":{"gpio":32,"closed_level":null}});
    settings.estop = serde_json::from_value(policy.clone()).unwrap();
    assert!(settings.render(5).is_err());
    policy["mesa"]["closed_level"] = json!("low");
    for gpio in [0, 19, 20, 21, 22, 23, 24, 31, 34] {
        policy["mesa"]["gpio"] = json!(gpio);
        settings.estop = serde_json::from_value(policy.clone()).unwrap();
        assert!(settings.render(5).is_err());
    }
    policy["mesa"]["gpio"] = json!(32);
    settings.estop = serde_json::from_value(policy.clone()).unwrap();
    settings.mesa.address = None;
    assert!(settings.render(5).is_err());
    policy["connection"] = json!("invalid");
    assert!(serde_json::from_value::<estop::EStop>(policy).is_err());
    settings.launcher.estop = "../estop.json".into();
    assert!(settings.validate_layout().is_err());
}

#[test]
fn live_profile_is_gated_and_wires_each_step_generator_once() {
    let mut settings = defaults();
    settings
        .change(
            5,
            changes(&[
                ("mesa.model", "7i92"),
                ("mesa.address", "192.0.2.9"),
                ("mesa.stepgens", "5"),
            ]),
        )
        .unwrap();
    settings.launcher.mode = "jog".into();
    assert!(settings.render(5).is_err());
    let v = &mut settings.launcher.verification;
    v.safety_chain = true;
    v.switch_inputs = true;
    v.drive_wiring_and_scale = true;
    for axis in "XYZBC".chars() {
        assert!(settings.render(5).is_err());
        settings
            .change(5, changes(&[(&format!("{axis}.scale"), "320")]))
            .unwrap();
    }
    let output = settings.render(5).unwrap();
    assert!(output.hal.contains("motion.homing-inhibit true"));
    assert!(output.hal.ends_with("addf hm2_7i92.0.write servo-thread\n"));
    assert_eq!(output.hal.matches(".position-cmd").count(), 5);
    for i in 0..5 {
        let pin = format!("hm2_7i92.0.stepgen.{i:02}");
        for pair in [
            format!("joint.{i}.motor-pos-cmd => {pin}.position-cmd"),
            format!("{pin}.position-fb => joint.{i}.motor-pos-fb"),
            format!("joint.{i}.amp-enable-out => {pin}.enable"),
        ] {
            assert_eq!(output.hal.matches(&pair).count(), 1);
        }
        assert_eq!(
            crate::ini::get(&output.ini, &format!("JOINT_{i}"), "MAX_VELOCITY"),
            Some("0.5")
        );
    }
    assert!(!settings.render(3).unwrap().hal.contains(".position-cmd"));
    assert_eq!(
        crate::ini::get(&output.ini, "BETTERCNC_JOG", "XY_MM_S"),
        Some("15")
    );
    assert_eq!(
        crate::ini::get(&output.ini, "BETTERCNC_JOG", "Z_MM_S"),
        Some("5")
    );
    for axis in ["B", "C"] {
        settings
            .change(5, changes(&[(&format!("{axis}.maxFeed"), "300")]))
            .unwrap();
    }
    let output = settings.render(5).unwrap();
    for (axis, joint) in [("B", "JOINT_3"), ("C", "JOINT_4")] {
        assert_eq!(
            crate::ini::get(&output.ini, "BETTERCNC_JOG", &format!("{axis}_DEG_S")),
            Some("5")
        );
        assert_eq!(
            crate::ini::get(&output.ini, joint, "MAX_VELOCITY"),
            Some("0.5")
        );
    }
    let jog_ini = output.ini;
    settings.launcher.mode = "ready".into();
    assert!(settings.render(5).is_err());
    let v = &mut settings.launcher.verification;
    v.motor_mapping = true;
    v.motor_directions = true;
    v.homing_speeds = true;
    let output = settings.render(5).unwrap();
    assert!(output.hal.contains("motion.homing-inhibit false"));
    for joint in ["JOINT_3", "JOINT_4"] {
        assert_eq!(
            crate::ini::get(&output.ini, joint, "MAX_VELOCITY"),
            Some("5")
        );
    }
    for (mode, ini) in [("jog", &jog_ini), ("ready", &output.ini)] {
        for i in 0..5 {
            let value = crate::ini::get(ini, &format!("JOINT_{i}"), "VOLATILE_HOME").unwrap();
            assert_eq!(value.parse::<i32>(), Ok(1), "{mode} joint {i}");
        }
    }
    assert_eq!(
        crate::ini::get(&output.ini, "JOINT_2", "MAX_VELOCITY"),
        Some("2")
    );
    assert_eq!(
        crate::ini::get(&output.ini, "BETTERCNC_HOMING", "MOTOR_DIRECTIONS_VERIFIED"),
        Some("YES")
    );
    wrap_c(&mut settings);
    let wrapped = settings.render(5).unwrap();
    assert_eq!(wrapped.hal, output.hal);
    assert_eq!(
        crate::ini::get(&wrapped.ini, "JOINT_4", "MAX_VELOCITY"),
        Some("5")
    );
    assert_eq!(crate::ini::get(&wrapped.ini, "JOINT_4", "MAX_LIMIT"), None);
    settings.change(5, changes(&[("X.maxFeed", "60")])).unwrap();
    assert!(settings.render(5).is_err());
}
