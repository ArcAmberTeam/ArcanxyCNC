//! PA owns the executable grammar; individual verbs live under commands.

use crate::{commands, permissions, startup_config::documents, terminal};
use std::io::{self, IsTerminal, Write};

fn choose() -> io::Result<Option<&'static str>> {
    println!("ArcnOS  /  PA    启动配置\r");
    for (index, name) in documents::FILES.iter().enumerate() {
        println!("  {}    {name}", index + 1);
    }
    print!("输入编号或文件名，回车退出 > ");
    io::stdout().flush()?;
    let mut answer = String::new();
    io::stdin().read_line(&mut answer)?;
    let name = answer.trim();
    if name.is_empty() {
        return Ok(None);
    }
    let file = name
        .parse::<usize>()
        .ok()
        .and_then(|index| index.checked_sub(1))
        .and_then(|index| documents::FILES.get(index).copied())
        .or_else(|| documents::resolve(name));
    file.map(Some)
        .ok_or_else(|| io::Error::other("未知启动配置文件"))
}

fn open_json(name: &str) -> u8 {
    match terminal::json_editor::open(name) {
        Ok(()) => 0,
        Err(error) => {
            eprintln!("pa: {error}");
            74
        }
    }
}

pub(crate) fn run() -> u8 {
    let arguments: Vec<_> = std::env::args_os().skip(1).collect();
    if arguments.is_empty() || arguments == ["--help"] || arguments == ["help"] {
        println!("ArcnOS  /  PA\n  pa manage               选择启动配置文件");
        for file in documents::FILES {
            println!("  pa manage {file}");
        }
        println!("轴文件也可以直接写 X.json、Y.json、Z.json、B.json、C.json");
        println!("^S 保存   ^D 直接退出（丢弃未保存修改）   ^Z 撤销   ^Y 重做");
        println!("Alt+A 标记   ^C 复制   ^V 粘贴   ^W 查找   ^G 帮助");
        println!("Ctrl+空格 / ^T 字段提示，输入关键词筛选，Enter 插入字段名，Tab 插入键值对");
        if !permissions::can_save_json() {
            println!("当前账户可查看和编辑，写入系统配置请用 sudo pa manage");
        }
        commands::manage::print_help();
        return 0;
    }
    let maintenance = permissions::authorize().is_ok();
    let interactive = io::stdin().is_terminal() && io::stdout().is_terminal();
    if arguments[0] == commands::manage::NAME {
        if arguments.len() == 1 && interactive {
            return match choose() {
                Ok(Some(name)) => open_json(name),
                Ok(None) => 0,
                Err(error) => {
                    eprintln!("pa: {error}");
                    64
                }
            };
        }
        if let [_, target] = arguments.as_slice() {
            if let Some(name) = target.to_str().and_then(documents::resolve) {
                if interactive {
                    return open_json(name);
                }
                if !maintenance || name != "launcher.json" {
                    println!("PA / {name}\nUse an interactive terminal or ssh -t to edit JSON.");
                    return 0;
                }
            }
        }
    }
    if !maintenance {
        eprintln!("pa: 使用 pa manage 选择启动配置文件。正式机床 INI 需要 cnc-maint 账户。");
        return 77;
    }
    if arguments[0] != commands::manage::NAME {
        eprintln!("pa: Unknown command. Use pa --help.");
        return 64;
    }
    let target = match commands::manage::parse(&arguments[1..]) {
        Ok(target) => target,
        Err(message) => {
            eprintln!("pa: {message}");
            return 64;
        }
    };
    match terminal::open(target, &mut std::io::stdin().lock(), &mut std::io::stdout()) {
        Ok(()) => 0,
        Err(error) => {
            betterlinuxcnc_error_client::report(
                "configuration",
                "ini_operation_failed",
                &error.to_string(),
            );
            eprintln!("pa: {error}");
            74
        }
    }
}
