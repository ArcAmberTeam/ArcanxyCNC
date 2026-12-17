//! Fixed JSON documents exposed to PA. A name is never treated as an OS path.
use super::{require, Settings};
use crate::configuration::Document;
use serde::{Deserialize, Serialize};
use std::{
    io::{self, Read, Write},
    net::Shutdown,
    os::unix::net::UnixStream,
    path::Path,
    time::Duration,
};

pub(crate) const FILES: [&str; 9] = [
    "launcher.json",
    "axes/X.json",
    "axes/Y.json",
    "axes/Z.json",
    "axes/B.json",
    "axes/C.json",
    "motors.json",
    "mesa.json",
    super::estop::FILE,
];

pub(crate) fn resolve(name: &str) -> Option<&'static str> {
    FILES.iter().copied().find(|file| {
        *file == name
            || file.strip_prefix("axes/").is_some_and(|short| {
                short.eq_ignore_ascii_case(name.strip_prefix("axes/").unwrap_or(name))
            })
    })
}

#[derive(Serialize, Deserialize)]
#[serde(tag = "operation", rename_all = "snake_case", deny_unknown_fields)]
pub(crate) enum Edit {
    ReadJson {
        target: String,
    },
    SaveJson {
        target: String,
        revision: String,
        content: String,
    },
}

// Published setup files are world-readable. Browsing them needs no access to
// the privileged socket and never reads a commissioned machine profile.
#[cfg(target_os = "linux")]
pub(crate) fn browse(name: &str) -> io::Result<Document> {
    let target = resolve(name).ok_or_else(|| io::Error::other("未知启动配置文件"))?;
    require(!super::machine_present()?, "已有正式机床配置")?;
    crate::configuration::load(&Path::new(super::ROOT).join(target))
}

pub(crate) fn exchange(request: Edit) -> io::Result<Document> {
    let bytes = serde_json::to_vec(&request)?;
    require(bytes.len() <= 16384, "配置请求超过 16 KiB")?;
    let mut stream = UnixStream::connect("/run/betterlinuxcnc-startup-config.sock")?;
    let timeout = Some(Duration::from_secs(90));
    stream.set_read_timeout(timeout)?;
    stream.set_write_timeout(timeout)?;
    stream.write_all(&bytes)?;
    stream.shutdown(Shutdown::Write)?;
    let mut response = Vec::new();
    stream.take(32769).read_to_end(&mut response)?;
    require(response.len() <= 32768, "配置响应过大")?;
    let value: serde_json::Value = serde_json::from_slice(&response)?;
    if let Some(message) = value["error"].as_str() {
        return Err(io::Error::other(message.to_owned()));
    }
    Ok(serde_json::from_value(value)?)
}

//--------//
// BEGIN: StartupDocument
impl Settings {
    fn axis_key(&self, name: &str) -> io::Result<String> {
        self.launcher
            .axis_files
            .iter()
            .find_map(|(axis, path)| (path == name).then(|| axis.clone()))
            .ok_or_else(|| io::Error::other("未知轴文件"))
    }

    fn replace_json(&mut self, name: &str, content: &str) -> io::Result<()> {
        match name {
            "launcher.json" => self.launcher = serde_json::from_str(content)?,
            "motors.json" => self.motors = serde_json::from_str(content)?,
            "mesa.json" => {
                // Accept legacy files on disk, but never reset a custom map by omission on save.
                let value: serde_json::Value = serde_json::from_str(content)?;
                require(
                    value.get("limit_inputs").is_some(),
                    "请保留完整的限位 GPIO 配置",
                )?;
                self.mesa = serde_json::from_str(content)?;
            }
            super::estop::FILE => self.estop = serde_json::from_str(content)?,
            _ => {
                let key = self.axis_key(name)?;
                self.axes.insert(key, serde_json::from_str(content)?);
            }
        }
        self.validate_layout()?;
        for count in self.launcher.profiles.keys() {
            self.render(*count)?;
        }
        Ok(())
    }

    pub(super) fn document(&mut self, edit: Edit, root: &Path) -> io::Result<Document> {
        let target = match &edit {
            Edit::ReadJson { target } | Edit::SaveJson { target, .. } => {
                resolve(target).ok_or_else(|| io::Error::other("未知启动配置文件"))?
            }
        };
        let before = self.revision()?;
        let revision = match edit {
            Edit::ReadJson { .. } => before,
            Edit::SaveJson {
                revision, content, ..
            } => {
                require(revision == before, "配置已被修改，请重新打开文件")?;
                self.replace_json(target, &content)?;
                self.commit(root, &before)?
            }
        };
        let text = match target {
            "launcher.json" => serde_json::to_string_pretty(&self.launcher)?,
            "motors.json" => serde_json::to_string_pretty(&self.motors)?,
            "mesa.json" => serde_json::to_string_pretty(&self.mesa)?,
            super::estop::FILE => serde_json::to_string_pretty(&self.estop)?,
            _ => serde_json::to_string_pretty(&self.axes[&self.axis_key(target)?])?,
        };
        Ok(Document {
            revision,
            content: text + "\n",
            label: target.to_owned(),
        })
    }
}
// END: StartupDocument
//--------//
