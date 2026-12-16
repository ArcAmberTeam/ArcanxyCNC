//! PA delegates text editing to an unprivileged, restricted GNU nano.
//! Its private scratch file is never a machine path or an active configuration.
#[cfg(target_os = "linux")]
mod menu;
#[cfg(target_os = "linux")]
mod pty;

#[cfg(target_os = "linux")]
use crate::{
    configuration::{self, Document},
    permissions,
    startup_config::{
        self,
        documents::{self, Edit},
        hints,
    },
};
use std::io;
#[cfg(target_os = "linux")]
use std::{
    fs,
    io::Read,
    os::unix::{fs::OpenOptionsExt, process::CommandExt},
    path::Path,
    process::Command,
};

#[cfg(not(target_os = "linux"))]
pub(crate) fn open(_: &str) -> io::Result<()> {
    Err(io::Error::other("PA requires Linux"))
}

#[cfg(target_os = "linux")]
fn save(path: &Path, name: &str, installed: bool, doc: &mut Document) -> io::Result<()> {
    let mut content = String::new();
    let file = fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)?;
    if !file.metadata()?.is_file() {
        return Err(io::Error::other("非普通文件"));
    }
    file.take(262145).read_to_string(&mut content)?;
    if content.len() > 262144 {
        return Err(io::Error::other("文件过大"));
    }
    *doc = if installed {
        configuration::save(name, &doc.revision, content)?
    } else {
        documents::exchange(Edit::SaveJson {
            target: name.to_owned(),
            revision: doc.revision.clone(),
            content,
        })?
    };
    Ok(())
}

#[cfg(target_os = "linux")]
pub(crate) fn open(name: &str) -> io::Result<()> {
    let name = documents::resolve(name).ok_or_else(|| io::Error::other("未知配置"))?;
    // SAFETY: read the actual account, never an environment-supplied identity.
    let (uid, effective) = unsafe { (libc::getuid(), libc::geteuid()) };
    if uid != effective {
        return Err(io::Error::other("PA 不接受身份不一致的进程"));
    }
    if uid == 0 {
        return Err(Command::new("/usr/sbin/runuser")
            .args(["-u", "linuxcnc", "--", "/usr/bin/pa", "manage", name])
            .current_dir("/")
            .env_clear()
            .env("TERM", "xterm-256color")
            .env("LANG", "C.UTF-8")
            .exec());
    }
    let installed = startup_config::machine_present()?;
    let writable = permissions::can_save_json();
    let mut doc = if installed {
        if name != "launcher.json" || permissions::authorize().is_err() {
            return Err(io::Error::other("正式机床使用专用维护账户和机床配置"));
        }
        configuration::read(name)?
    } else if !writable {
        documents::browse(name)?
    } else {
        documents::exchange(Edit::ReadJson {
            target: name.into(),
        })?
    };
    use std::os::unix::fs::PermissionsExt;
    let scratch = tempfile::Builder::new()
        .prefix("pa-")
        .permissions(fs::Permissions::from_mode(0o700))
        .tempdir_in("/tmp")?;
    let dir = scratch.path();
    let filename = name.strip_prefix("axes/").unwrap_or(name);
    let path = dir.join(filename);
    fs::write(&path, &doc.content)?;
    fs::write(dir.join("pa.nanorc"), include_str!("pa.nanorc"))?;
    let mut child = Command::new("/usr/bin/nano");
    child
        .current_dir(dir)
        .env_clear()
        .env("LANG", "C.UTF-8")
        .env("TERM", "xterm-256color")
        .env("HOME", dir)
        .env("PATH", "/usr/bin:/bin")
        .args(["--restricted", "--rcfile=pa.nanorc", "--", filename]);
    let menu = menu::Menu::new(hints::fields(name, installed));
    pty::edit(child, &path, menu, writable, || {
        if !writable {
            return Err(io::Error::other("需授权，请用 sudo pa manage 打开"));
        }
        save(&path, name, installed, &mut doc)
    })
}
