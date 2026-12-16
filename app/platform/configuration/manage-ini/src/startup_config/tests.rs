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
        assert_eq!(result.values["X.maxFeed"], "300");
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
