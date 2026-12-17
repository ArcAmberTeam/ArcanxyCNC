//! Startup configuration for machines that have no commissioned controller profile.
//! Existing machine installations keep their guarded profile and switch workflow.

pub(super) mod documents;
mod estop;
pub(crate) mod hints;
mod homing;
mod render;
mod runtime;
mod store;

use crate::{
    axis_parameters::{self, Request, Values},
    configuration,
};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeMap,
    env, fs,
    io::{self, Write},
    path::Path,
};

const ROOT: &str = "/etc/betterlinuxcnc/startup-configuration";
const DEFAULTS: &str = "/usr/share/betterlinuxcnc/startup-configuration";
const MACHINE: &str = "/etc/betterlinuxcnc/launcher.json";
const LAYOUTS: [(u8, &str); 3] = [(3, "XYZ"), (4, "XYZC"), (5, "XYZBC")];

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct JogSpeed {
    xy: f64,
    z: f64,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Profile {
    axes: String,
    ini: String,
    hal: String,
    #[serde(
        default,
        rename = "Manual-homing",
        skip_serializing_if = "Vec::is_empty"
    )]
    manual_homing: Vec<char>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    zhulong_z_first: Option<homing::ZFirst>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    jog_mm_s: Option<JogSpeed>,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Launcher {
    schema_version: u8,
    mode: String,
    #[serde(default)]
    verification: runtime::Verification,
    selected_axis_count: u8,
    profiles: BTreeMap<u8, Profile>,
    axis_files: BTreeMap<String, String>,
    motors: String,
    mesa: String,
    estop: String,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Mesa {
    model: Option<String>,
    address: Option<std::net::Ipv4Addr>,
    stepgens: Option<u8>,
    #[serde(default)]
    limit_inputs: homing::LimitInputs,
}

#[derive(Serialize)]
struct Settings {
    launcher: Launcher,
    axes: BTreeMap<String, BTreeMap<u8, Values>>,
    motors: BTreeMap<u8, BTreeMap<String, Values>>,
    mesa: Mesa,
    estop: estop::EStop,
}

fn require(ok: bool, reason: &str) -> io::Result<()> {
    if ok {
        Ok(())
    } else {
        Err(io::Error::other(reason))
    }
}

impl Launcher {
    fn validate(&self) -> io::Result<()> {
        require(
            self.schema_version == 1
                && matches!(self.mode.as_str(), "setup" | "jog" | "ready")
                && self.profiles.len() == LAYOUTS.len()
                && self.profiles.contains_key(&self.selected_axis_count)
                && self.motors == "motors.json"
                && self.mesa == "mesa.json"
                && self.estop == estop::FILE
                && self.axis_files.len() == 5,
            "无效的启动配置入口",
        )?;
        for (count, axes) in LAYOUTS {
            require(
                self.profiles.get(&count).is_some_and(|p| {
                    p.axes == axes
                        && p.ini == format!("generated/axis-{count}.ini")
                        && p.hal == format!("generated/axis-{count}.hal")
                }),
                "轴方案或输出路径无效",
            )?;
            for axis in axes.chars() {
                require(
                    self.axis_files.get(&axis.to_string()) == Some(&format!("axes/{axis}.json")),
                    "轴配置引用无效",
                )?;
            }
        }
        Ok(())
    }
}

//--------//
// BEGIN: StartupSettings
impl Settings {
    fn revision(&self) -> io::Result<String> {
        Ok(format!("{:x}", Sha256::digest(serde_json::to_vec(self)?)))
    }

    fn status(&self) -> Value {
        let profiles: Vec<_> = self
            .launcher
            .profiles
            .iter()
            .map(|(count, p)| {
                json!({
                    "axis_count":count, "axes":p.axes, "available":false, "reason":""
                })
            })
            .collect();
        json!({"schema_version":1, "component":"axis-profile", "setup":true,
            "runtime":self.launcher.mode,
            "selected_axis_count":self.launcher.selected_axis_count,
            "configured_axis_count":null, "profiles":profiles, "operation":null})
    }

    fn change(&mut self, count: u8, changes: Values) -> io::Result<()> {
        let profile = self
            .launcher
            .profiles
            .get(&count)
            .ok_or_else(|| io::Error::other("无效轴方案"))?;
        for (key, value) in changes {
            require(value.len() <= 64, "参数值过长")?;
            let (axis, field) = key
                .split_once('.')
                .ok_or_else(|| io::Error::other("无效的参数名"))?;
            if axis == "mesa" {
                match field {
                    "model" => self.mesa.model = (!value.is_empty()).then_some(value),
                    "address" => self.mesa.address = optional(&value)?,
                    "stepgens" => self.mesa.stepgens = optional(&value)?,
                    _ => return Err(io::Error::other("无效的 Mesa 参数")),
                }
                continue;
            }
            require(
                axis.len() == 1 && profile.axes.contains(axis),
                "轴不属于当前方案",
            )?;
            let target = if motor_field(field) {
                self.motors.get_mut(&count).and_then(|m| m.get_mut(axis))
            } else {
                self.axes.get_mut(axis).and_then(|a| a.get_mut(&count))
            }
            .ok_or_else(|| io::Error::other("缺少轴配置"))?;
            if value.is_empty() {
                require(target.remove(field).is_some(), "没有此配置项")?;
            } else {
                target.insert(field.to_string(), value);
            }
        }
        self.launcher.selected_axis_count = count;
        Ok(())
    }

    fn request(&mut self, request: Request, root: &Path) -> io::Result<Value> {
        let before = self.revision()?;
        let count = match request {
            Request::Read { count } => count,
            Request::Save {
                count,
                revision,
                changes,
            } => {
                require(before == revision, "配置已更改，请刷新后再保存")?;
                self.change(count, changes)?;
                count
            }
        };
        let rendered = self.render(count)?;
        let revision = self.commit(root, &before)?;
        Ok(json!({"revision":revision,"values":rendered.values}))
    }

    fn commit(&self, root: &Path, before: &str) -> io::Result<String> {
        let revision = self.revision()?;
        if before != revision {
            self.require_reviewed_settings(Self::load(root)?)?;
            configuration::backup_stopped()?;
            require(
                !machine_present()? && Self::load(root)?.revision()? == before,
                "备份期间配置已改变，请刷新",
            )?;
            self.publish(root, true)?;
        }
        Ok(revision)
    }
}
// END: StartupSettings
//--------//

fn optional<T: std::str::FromStr>(value: &str) -> io::Result<Option<T>> {
    if value.is_empty() {
        Ok(None)
    } else {
        value
            .parse()
            .map(Some)
            .map_err(|_| io::Error::other("Mesa 地址或通道数无效"))
    }
}

fn motor_field(field: &str) -> bool {
    matches!(field, "scale" | "direction" | "drive" | "ratio")
}

pub(super) fn machine_present() -> io::Result<bool> {
    match fs::symlink_metadata(MACHINE) {
        Ok(_) => Ok(true),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error),
    }
}

#[derive(Deserialize)]
#[serde(untagged)]
enum Message {
    Axis(Request),
    Json(documents::Edit),
}

fn serve() -> io::Result<Value> {
    let uid = axis_parameters::peer_uid()?;
    let operator = uid != 0 && crate::permissions::account_uid(c"linuxcnc") == Ok(uid);
    let maintenance = uid != 0 && crate::permissions::account_uid(c"cnc-maint") == Ok(uid);
    require(operator || maintenance, "未授权的配置请求")?;
    let message: Message = serde_json::from_slice(&axis_parameters::input(16384)?)?;
    let write = match message {
        Message::Axis(request) if machine_present()? => {
            require(operator, "需要操作员账户")?;
            return axis_parameters::installed_profile(request);
        }
        Message::Axis(ref request) => {
            require(operator, "需要操作员账户")?;
            matches!(request, Request::Save { .. })
        }
        Message::Json(ref edit) => matches!(edit, documents::Edit::SaveJson { .. }),
    };
    let _lease = configuration::configuration_lock(write)?;
    let _update = if write {
        let lock = configuration::update_lock()?;
        configuration::stopped()?;
        Some(lock)
    } else {
        None
    };
    require(
        !machine_present()?,
        "已有正式机床配置，无法修改离线启动文件",
    )?;
    let root = Path::new(ROOT);
    let mut settings = Settings::load(root)?;
    match message {
        Message::Axis(request) => settings.request(request, root),
        Message::Json(edit) => Ok(serde_json::to_value(settings.document(edit, root)?)?),
    }
}

pub(super) fn run() -> io::Result<()> {
    let args: Vec<_> = env::args_os().skip(1).collect();
    require(args.len() == 1, "Expected init, status or serve")?;
    let root = Path::new(ROOT);
    if args[0] == "status" {
        let _lease = configuration::configuration_lock(false)?;
        require(!machine_present()?, "已有机床配置")?;
        let settings = Settings::load(root)?;
        settings.verify_runtime(root)?;
        return Ok(serde_json::to_writer(io::stdout(), &settings.status())?);
    }
    // SAFETY: these calls read process credentials only.
    require(
        cfg!(target_os = "linux") && unsafe { libc::getuid() == 0 && libc::geteuid() == 0 },
        "Root service required",
    )?;
    if args[0] == "init" {
        let _lease = configuration::configuration_lock(true)?;
        if !machine_present()? {
            store::initialize(root, Path::new(DEFAULTS))?;
        }
    } else if args[0] == "serve" {
        let reply = serve().unwrap_or_else(|e| json!({"error":e.to_string()}));
        serde_json::to_writer(io::stdout().lock(), &reply)?;
        io::stdout().flush()?;
    } else {
        return Err(io::Error::other("Unknown startup configuration operation"));
    }
    Ok(())
}

#[cfg(test)]
mod tests;
