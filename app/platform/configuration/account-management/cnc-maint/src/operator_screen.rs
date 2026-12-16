//! Authorize account setup from the supervised desktop on the active machine seat.
use super::{command, Credentials, Result};
use std::{fs, path::Path};

fn loginctl(args: &[&str]) -> Result<String> {
    let output = command("/usr/bin/loginctl").args(args).output()?;
    if !output.status.success() {
        return Err("Local graphical session unavailable".into());
    }
    Ok(String::from_utf8(output.stdout)?)
}

fn cgroup(pid: i32) -> Result<String> {
    let groups = fs::read_to_string(format!("/proc/{pid}/cgroup"))?;
    groups
        .lines()
        .find_map(|line| line.strip_prefix("0::"))
        .map(str::to_owned)
        .ok_or_else(|| "Missing process scope".into())
}

fn parent(pid: i32, uid: u32) -> Result<i32> {
    let status = fs::read_to_string(format!("/proc/{pid}/status"))?;
    let field = |name: &str| status.lines().find_map(|line| line.strip_prefix(name));
    let ids = field("Uid:").ok_or("Missing process identity")?;
    if !ids
        .split_whitespace()
        .map(|s| s.parse::<u32>().ok())
        .eq([Some(uid); 4])
    {
        return Err("Unexpected desktop identity".into());
    }
    Ok(field("PPid:")
        .ok_or("Missing parent process")?
        .trim()
        .parse()?)
}

fn desktop_scope(group: &str, uid: u32, pid: i32, session: &str) -> bool {
    group == format!("/user.slice/user-{uid}.slice/session-{session}.scope")
        || group
            == format!(
                r"/user.slice/user-{uid}.slice/user@{uid}.service/app.slice/app-betterlinuxcnc\x2dui-{pid}.scope"
            )
}

// The offline kiosk runs outside the controller service. Check the actual
// Electron parent and the kiosk supervisor on this seat, including when
// systemd has moved Electron into its own application scope.
fn supervised(peer: &Credentials, session: &str) -> Result<()> {
    let group = cgroup(peer.pid)?;
    let user = format!("user@{}.service", peer.uid);
    if group.split('/').any(|part| part == user)
        && group.ends_with("/betterlinuxcnc-launcher.service")
    {
        return Ok(());
    }
    let desktop = parent(peer.pid, peer.uid)?;
    if !desktop_scope(&group, peer.uid, desktop, session)
        || cgroup(desktop)? != group
        || fs::read_link(format!("/proc/{desktop}/exe"))?
            != Path::new("/usr/lib/betterlinuxcnc/desktop/betterlinuxcnc-desktop")
    {
        return Err("Machine desktop required".into());
    }
    let kiosk = parent(desktop, peer.uid)?;
    let args = fs::read(format!("/proc/{kiosk}/cmdline"))?;
    if cgroup(kiosk)? != format!("/user.slice/user-{}.slice/session-{session}.scope",peer.uid)
        || !args.ends_with(b"/usr/bin/betterlinuxcnc-launch\0--kiosk-session\0--config\0/etc/betterlinuxcnc/launcher.json\0")
    {
        return Err("Local kiosk supervisor required".into());
    }
    Ok(())
}

pub(super) fn require(peer: &Credentials) -> Result<()> {
    let session = loginctl(&["show-user", "linuxcnc", "--property=Display", "--value"])?;
    let id = session.trim();
    if id.is_empty() || !id.bytes().all(|c| c.is_ascii_alphanumeric()) {
        return Err("Missing graphical session".into());
    }
    let properties = loginctl(&["show-session", id])?;
    if ![
        "Name=linuxcnc",
        "Seat=seat0",
        "Active=yes",
        "Remote=no",
        "Type=x11",
        "LockedHint=no",
    ]
    .iter()
    .all(|expected| properties.lines().any(|line| line == *expected))
    {
        return Err("Active local operator screen required".into());
    }
    supervised(peer, id)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn kiosk_requires_the_active_session_or_the_exact_desktop_scope() {
        let scope = r"/user.slice/user-1001.slice/user@1001.service/app.slice/app-betterlinuxcnc\x2dui-16482.scope";
        assert!(desktop_scope(scope, 1001, 16482, "6"));
        assert!(desktop_scope(
            "/user.slice/user-1001.slice/session-6.scope",
            1001,
            16482,
            "6"
        ));
        assert!(!desktop_scope(scope, 1001, 22, "6"));
        assert!(!desktop_scope(scope, 1002, 16482, "6"));
        assert!(!desktop_scope(
            "/user.slice/user-1001.slice/session-7.scope",
            1001,
            16482,
            "6"
        ));
        assert!(!desktop_scope(&format!("{scope}/shell"), 1001, 16482, "6"));
    }
}
