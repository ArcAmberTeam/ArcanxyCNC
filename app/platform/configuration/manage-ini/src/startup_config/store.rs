//! Keep the JSON documents and all derived files in a single directory generation.
use super::{require, Launcher, Settings, LAYOUTS};
use crate::configuration;
use serde::{de::DeserializeOwned, Serialize};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    io::{self, Write},
    os::unix::fs::PermissionsExt,
    path::Path,
};

fn read<T: DeserializeOwned>(root: &Path, name: &str) -> io::Result<T> {
    let data = configuration::load(&root.join(name))?;
    Ok(serde_json::from_str(&data.content)?)
}

fn encode(data: &impl Serialize) -> io::Result<String> {
    Ok(serde_json::to_string_pretty(data)? + "\n")
}

pub(super) fn initialize(root: &Path, defaults: &Path) -> io::Result<()> {
    match fs::symlink_metadata(root) {
        Ok(_) => {
            let mut entry: serde_json::Value = read(root, "launcher.json")?;
            if entry.get("estop").is_some() {
                Settings::load(root)?;
                return Ok(());
            }
            // An older setup tree has neither reference nor file. Do not silently
            // replace a missing, damaged or unreferenced external stop policy.
            require(
                entry.is_object()
                    && fs::symlink_metadata(root.join(super::estop::FILE))
                        .is_err_and(|e| e.kind() == io::ErrorKind::NotFound),
                "急停配置引用缺失，请检查原配置",
            )?;
            configuration::stopped()?;
            entry["estop"] = super::estop::FILE.into();
            let launcher: Launcher = serde_json::from_value(entry)?;
            let settings = Settings::load_parts(root, launcher, defaults)?;
            let mut files = settings.files()?;
            files.remove(super::estop::FILE);
            check_tree(root, &files)?;
            // Keep all existing axis settings and generated artifacts byte-for-byte.
            for (path, text) in &mut files {
                if path != "launcher.json" {
                    *text = configuration::load(&root.join(path))?.content;
                }
            }
            files.insert(super::estop::FILE.into(), encode(&settings.estop)?);
            publish_files(root, files, true)
        }
        Err(e) if e.kind() == io::ErrorKind::NotFound => {
            configuration::trusted(
                root.parent()
                    .ok_or_else(|| io::Error::other("Missing configuration parent"))?,
            )?;
            Settings::load(defaults)?.publish(root, false)
        }
        Err(e) => Err(e),
    }
}

//--------//
// BEGIN: ConfigurationTransaction
impl Settings {
    pub(super) fn load(root: &Path) -> io::Result<Self> {
        let launcher: Launcher = read(root, "launcher.json")?;
        Self::load_parts(root, launcher, root)
    }

    fn load_parts(root: &Path, launcher: Launcher, estop_dir: &Path) -> io::Result<Self> {
        launcher.validate()?;
        let mut axes = BTreeMap::new();
        for (axis, name) in &launcher.axis_files {
            axes.insert(axis.clone(), read(root, name)?);
        }
        let settings = Self {
            axes,
            motors: read(root, &launcher.motors)?,
            mesa: read(root, &launcher.mesa)?,
            estop: read(estop_dir, &launcher.estop)?,
            launcher,
        };
        settings.validate_layout()?;
        for (count, _) in LAYOUTS {
            settings.render(count)?;
        }
        Ok(settings)
    }

    pub(super) fn validate_layout(&self) -> io::Result<()> {
        self.launcher.validate()?;
        require(
            self.axes.len() == 5 && self.motors.len() == 3,
            "配置文件不完整",
        )?;
        for axis in ["X", "Y", "Z", "B", "C"] {
            let profiles = self
                .axes
                .get(axis)
                .ok_or_else(|| io::Error::other("缺少轴文件"))?;
            let expected = LAYOUTS
                .iter()
                .filter(|(_, layout)| layout.contains(axis))
                .map(|(n, _)| *n);
            require(profiles.keys().copied().eq(expected), "轴和方案不匹配")?;
        }
        for (count, layout) in LAYOUTS {
            let motors = self
                .motors
                .get(&count)
                .ok_or_else(|| io::Error::other("缺少电机配置"))?;
            require(
                motors.len() == layout.len()
                    && layout.chars().all(|c| motors.contains_key(&c.to_string())),
                "电机和轴不匹配",
            )?;
        }
        Ok(())
    }

    fn files(&self) -> io::Result<BTreeMap<String, String>> {
        self.validate_layout()?;
        let mut files = BTreeMap::from([
            ("launcher.json".into(), encode(&self.launcher)?),
            (self.launcher.mesa.clone(), encode(&self.mesa)?),
            (self.launcher.estop.clone(), encode(&self.estop)?),
            (self.launcher.motors.clone(), encode(&self.motors)?),
        ]);
        for (axis, path) in &self.launcher.axis_files {
            files.insert(path.clone(), encode(&self.axes[axis])?);
        }
        for (&count, profile) in &self.launcher.profiles {
            let output = self.render(count)?;
            files.insert(profile.ini.clone(), output.ini);
            files.insert(profile.hal.clone(), output.hal);
        }
        if self.launcher.mode != "setup" {
            files.insert(
                super::runtime::ENTRY.into(),
                encode(&serde_json::json!({"ini":"axis-5.ini"}))?,
            );
        }
        Ok(files)
    }

    pub(super) fn verify_runtime(&self, root: &Path) -> io::Result<()> {
        if self.launcher.mode == "setup" {
            return require(
                !root.join(super::runtime::ENTRY).try_exists()?,
                "离线配置中存在运行入口",
            );
        }
        let files = self.files()?;
        check_tree(root, &files)?;
        for (name, expected) in files {
            if name.starts_with("generated/") {
                require(
                    configuration::load(&root.join(name))?.content == expected,
                    "运行配置与 JSON 不一致，拒绝启动",
                )?;
            }
        }
        Ok(())
    }

    pub(super) fn publish(&self, root: &Path, replace: bool) -> io::Result<()> {
        let files = self.files()?;
        if replace {
            check_tree(root, &Self::load(root)?.files()?)?;
        }
        publish_files(root, files, replace)
    }
}
// END: ConfigurationTransaction
//--------//

fn publish_files(root: &Path, files: BTreeMap<String, String>, replace: bool) -> io::Result<()> {
    let parent = root
        .parent()
        .ok_or_else(|| io::Error::other("Missing setup parent"))?;
    let stage = tempfile::Builder::new()
        .prefix(".startup-")
        .tempdir_in(parent)?;
    let dir = stage.path();
    for sub in ["axes", "generated"] {
        fs::create_dir(dir.join(sub))?;
    }
    for (path, text) in files {
        let mut file = fs::File::create_new(dir.join(path))?;
        file.write_all(text.as_bytes())?;
        file.set_permissions(fs::Permissions::from_mode(0o644))?;
        file.sync_all()?;
    }
    for sub in ["axes", "generated", ""] {
        let folder = fs::File::open(dir.join(sub))?;
        folder.set_permissions(fs::Permissions::from_mode(0o755))?;
        folder.sync_all()?;
    }
    publish_directory(dir, root, replace)?;
    fs::File::open(parent)?.sync_all()
}

fn check_tree(root: &Path, files: &BTreeMap<String, String>) -> io::Result<()> {
    let mut expected: BTreeSet<_> = files.keys().map(|name| root.join(name)).collect();
    for sub in ["axes", "generated"] {
        expected.insert(root.join(sub));
    }
    for sub in ["", "axes", "generated"] {
        let dir = root.join(sub);
        configuration::trusted(&dir)?;
        for entry in fs::read_dir(&dir)? {
            let entry = entry?;
            let path = entry.path();
            let kind = entry.file_type()?;
            require(
                expected.remove(&path) && (kind.is_file() || (kind.is_dir() && sub.is_empty())),
                "启动配置目录包含未管理文件，已保留原配置",
            )?;
            if kind.is_file() {
                configuration::trusted(&path)?;
            }
        }
    }
    require(expected.is_empty(), "启动配置不完整，请先检查原配置")
}

#[cfg(target_os = "linux")]
fn publish_directory(stage: &Path, target: &Path, replace: bool) -> io::Result<()> {
    let src = std::ffi::CString::new(stage.as_os_str().as_encoded_bytes())?;
    let dst = std::ffi::CString::new(target.as_os_str().as_encoded_bytes())?;
    let flags = if replace {
        libc::RENAME_EXCHANGE
    } else {
        libc::RENAME_NOREPLACE
    };
    // SAFETY: both paths are fixed descendants of one root-owned parent. They
    // remain allocated through the syscall. The old tree moves to TempDir.
    if unsafe {
        libc::renameat2(
            libc::AT_FDCWD,
            src.as_ptr(),
            libc::AT_FDCWD,
            dst.as_ptr(),
            flags,
        )
    } != 0
    {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

#[cfg(not(target_os = "linux"))]
fn publish_directory(_: &Path, _: &Path, _: bool) -> io::Result<()> {
    Err(io::Error::other("Startup configuration requires Linux"))
}
