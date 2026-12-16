//! Nano owns the edit buffer. PA owns the bottom rows, completion, and durable saves.
use super::super::screen::{line, Screen};
use super::menu::Menu;
use std::{
    ffi::CString,
    fs::File,
    io::{self, Read, Write},
    os::{
        fd::{AsFd, AsRawFd, FromRawFd},
        unix::process::CommandExt,
    },
    path::Path,
    process::{Child, Command},
};

fn size() -> io::Result<libc::winsize> {
    // SAFETY: stdout is a TTY. The ioctl writes a winsize into initialized storage.
    let mut size: libc::winsize = unsafe { std::mem::zeroed() };
    if unsafe { libc::ioctl(1, libc::TIOCGWINSZ, &mut size) } < 0 {
        return Err(io::Error::last_os_error());
    }
    size.ws_row = size.ws_row.clamp(6, 512) - 2;
    size.ws_col = size.ws_col.clamp(12, 2048);
    Ok(size)
}

fn spawn(mut command: Command, size: &libc::winsize) -> io::Result<(File, Child)> {
    let (mut master, mut slave) = (-1, -1);
    // SAFETY: openpty initializes both file descriptors. No name buffer is requested.
    if unsafe {
        libc::openpty(
            &mut master,
            &mut slave,
            std::ptr::null_mut(),
            std::ptr::null(),
            size,
        )
    } < 0
    {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: take ownership of the new descriptors exactly once.
    let (master, slave) = unsafe { (File::from_raw_fd(master), File::from_raw_fd(slave)) };
    for fd in [&master, &slave] {
        // SAFETY: only the stdio copies should survive exec.
        if unsafe { libc::fcntl(fd.as_raw_fd(), libc::F_SETFD, libc::FD_CLOEXEC) } < 0 {
            return Err(io::Error::last_os_error());
        }
    }
    command
        .stdin(slave.try_clone()?)
        .stdout(slave.try_clone()?)
        .stderr(slave);
    // SAFETY: only session/terminal syscalls run between fork and exec.
    unsafe {
        command.pre_exec(|| {
            if libc::setsid() < 0 || libc::ioctl(0, libc::TIOCSCTTY, 0) < 0 {
                return Err(io::Error::last_os_error());
            }
            Ok(())
        });
    }
    Ok((master, command.spawn()?))
}

fn watch(path: &Path) -> io::Result<File> {
    let name = CString::new(path.as_os_str().as_encoded_bytes())?;
    // SAFETY: the returned descriptor is owned by File. The directory name is NUL-terminated.
    let fd = unsafe { libc::inotify_init1(libc::IN_NONBLOCK | libc::IN_CLOEXEC) };
    if fd < 0 {
        return Err(io::Error::last_os_error());
    }
    let file = unsafe { File::from_raw_fd(fd) };
    if unsafe {
        libc::inotify_add_watch(fd, name.as_ptr(), libc::IN_CLOSE_WRITE | libc::IN_MOVED_TO)
    } < 0
    {
        return Err(io::Error::last_os_error());
    }
    Ok(file)
}

fn redraw(
    size: &libc::winsize,
    menu: &Menu,
    writable: bool,
    status: Option<&Result<(), String>>,
) -> io::Result<()> {
    let rows = usize::from(size.ws_row);
    let width = usize::from(size.ws_col);
    let mut output = String::from("\x1b7");
    if menu.active {
        menu.draw(&mut output, rows, width);
    }
    let actions = [
        [
            ("^S", "保存"),
            ("^D", "退出"),
            ("^Z", "撤销"),
            ("^Y", "重做"),
            ("^C", "复制"),
            ("^V", "粘贴"),
        ],
        [
            ("^T", "提示"),
            ("M-A", "标记"),
            ("^W", "查找"),
            ("^\\", "替换"),
            ("^K", "剪切"),
            ("^G", "帮助"),
        ],
    ];
    for (row, keys) in actions.iter().enumerate() {
        for (i, (key, title)) in keys.iter().enumerate() {
            let start = i * width / keys.len();
            let span = (i + 1) * width / keys.len() - start;
            let column = start + 1;
            let length = key.len().min(span);
            line(
                &mut output,
                rows + 1 + row,
                column,
                length,
                "\x1b[0;30;107m",
                key,
            );
            let label = if span >= 8 {
                format!(" {title}")
            } else {
                title.to_string()
            };
            line(
                &mut output,
                rows + 1 + row,
                column + length,
                span - length,
                "\x1b[0;97;40m",
                &label,
            );
        }
    }
    if !writable && !menu.active && status.is_none() {
        line(
            &mut output,
            rows,
            1,
            width,
            "\x1b[0;30;103m",
            " PA · 临时编辑，写入系统请用 sudo pa manage",
        );
    }
    if let Some(result) = status.filter(|_| !menu.active) {
        match result {
            Ok(()) => line(
                &mut output,
                rows,
                1,
                width,
                "\x1b[0;30;102m",
                " PA · 已保存 Saved",
            ),
            Err(error) => line(
                &mut output,
                rows,
                1,
                width,
                "\x1b[0;97;41m",
                &format!(" PA · 未保存 Error  {error}"),
            ),
        }
    }
    output.push_str("\x1b[0m\x1b8\x1b[?25h");
    let mut stdout = io::stdout().lock();
    stdout.write_all(output.as_bytes())?;
    stdout.flush()
}

fn pending(fd: i32) -> libc::pollfd {
    libc::pollfd {
        fd,
        events: libc::POLLIN,
        revents: 0,
    }
}

//--------//
// BEGIN: NanoSession
pub(super) fn edit(
    command: Command,
    path: &Path,
    mut menu: Menu,
    writable: bool,
    mut save: impl FnMut() -> io::Result<()>,
) -> io::Result<()> {
    let mut watch = watch(
        path.parent()
            .ok_or_else(|| io::Error::other("Missing scratch directory"))?,
    )?;
    let mut dimensions = size()?;
    let _screen = Screen::enter()?;
    let (mut master, mut child) = spawn(command, &dimensions)?;
    let mut status = None;
    let mut dirty = true;
    let mut show_status = false;
    let result = (|| {
        let mut buffer = [0u8; 8192];
        let mut input = File::from(io::stdin().as_fd().try_clone_to_owned()?);
        loop {
            let current = size()?;
            if (current.ws_row, current.ws_col) != (dimensions.ws_row, dimensions.ws_col) {
                dimensions = current;
                // SAFETY: the PTY and winsize stay valid during this ioctl.
                if unsafe { libc::ioctl(master.as_raw_fd(), libc::TIOCSWINSZ, &dimensions) } < 0 {
                    return Err(io::Error::last_os_error());
                }
                dirty = true;
            }
            let mut fds = [
                pending(0),
                pending(master.as_raw_fd()),
                pending(watch.as_raw_fd()),
            ];
            // SAFETY: poll is given the exact length of the writable array.
            let ready = unsafe {
                libc::poll(
                    fds.as_mut_ptr(),
                    fds.len() as libc::nfds_t,
                    if dirty { 25 } else { 120 },
                )
            };
            if ready < 0 {
                let error = io::Error::last_os_error();
                if error.kind() == io::ErrorKind::Interrupted {
                    continue;
                }
                return Err(error);
            }
            if fds[2].revents & libc::POLLIN != 0 {
                let _events = watch.read(&mut buffer)?;
                status = Some(save().map_err(|e| {
                    e.to_string()
                        .chars()
                        .filter(|c| !c.is_control())
                        .take(180)
                        .collect()
                }));
                show_status = true;
                dirty = true;
            }
            if fds[1].revents & libc::POLLIN != 0 {
                match master.read(&mut buffer) {
                    Ok(0) => break,
                    Ok(n) => {
                        let mut stdout = io::stdout().lock();
                        stdout.write_all(&buffer[..n])?;
                        stdout.flush()?;
                        dirty = true;
                    }
                    Err(e) if e.raw_os_error() == Some(libc::EIO) => break,
                    Err(e) => return Err(e),
                }
            } else if fds[1].revents != 0 {
                break;
            }
            if fds[0].revents & libc::POLLIN != 0 {
                let n = input.read(&mut buffer[..1024])?;
                if n == 0 {
                    break;
                }
                let mut keys = Vec::new();
                for key in &buffer[..n] {
                    menu.input(*key, &mut keys);
                }
                if show_status {
                    show_status = false;
                    keys.insert(0, 12);
                }
                master.write_all(&keys)?;
                dirty = true;
            } else if fds[0].revents != 0 {
                break;
            }
            if ready == 0 && dirty {
                let mut keys = Vec::new();
                menu.timeout(&mut keys);
                master.write_all(&keys)?;
                redraw(
                    &dimensions,
                    &menu,
                    writable,
                    status.as_ref().filter(|_| show_status),
                )?;
                dirty = false;
            }
        }
        Ok(())
    })();
    drop(master);
    if result.is_err() {
        let _ = child.kill();
    }
    let exit = child.wait()?;
    result?;
    if let Some(Err(message)) = status {
        return Err(io::Error::other(message));
    }
    if !exit.success() {
        return Err(io::Error::other(format!("nano: {exit}")));
    }
    Ok(())
}
// END: NanoSession
//--------//
