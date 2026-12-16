//! In-terminal completion overlay. Only schema-owned text can be inserted.
use super::super::screen::line;
use crate::startup_config::hints::Hint;

pub(super) struct Menu {
    fields: Vec<Hint>,
    query: String,
    index: usize,
    pub active: bool,
    escape: u8,
}

impl Menu {
    pub fn new(fields: Vec<Hint>) -> Self {
        Self {
            fields,
            query: String::new(),
            index: 0,
            active: false,
            escape: 0,
        }
    }

    fn matches(&self) -> Vec<Hint> {
        self.fields
            .iter()
            .copied()
            .filter(|h| h.key.to_ascii_lowercase().contains(&self.query))
            .collect()
    }

    fn close(&mut self, output: &mut Vec<u8>) {
        self.active = false;
        self.escape = 0;
        output.push(12); // Ask nano to repaint the area covered by the popup.
    }

    pub fn timeout(&mut self, output: &mut Vec<u8>) {
        if self.escape != 0 {
            self.close(output);
        }
    }

    pub fn input(&mut self, key: u8, output: &mut Vec<u8>) {
        if !self.active {
            if matches!(key, 0 | 20) {
                self.active = true;
                self.query.clear();
                self.index = 0;
            } else if key == 4 {
                // The child uses the C locale. Decline nano's dirty-buffer prompt.
                output.extend_from_slice(b"\x18n");
            } else {
                output.push(key);
            }
            return;
        }
        let key = match (self.escape, key) {
            (1, b'[' | b'O') => {
                self.escape = 2;
                return;
            }
            (2, b'A') => 16,
            (2, b'B') => 14,
            (_, 27) => {
                self.escape = 1;
                return;
            }
            _ => key,
        };
        self.escape = 0;
        let matches = self.matches();
        let count = matches.len().max(1);
        match key {
            16 => self.index = (self.index + count - 1) % count,
            14 => self.index = (self.index + 1) % count,
            8 | 127 => {
                self.query.pop();
                self.index = 0;
            }
            13 | 10 | 9 => {
                if let Some(item) = matches.get(self.index) {
                    self.close(output);
                    if key == 9 {
                        output.extend_from_slice(item.snippet().as_bytes());
                        if item.snippet().ends_with("\"\"") {
                            output.push(2);
                        }
                    } else {
                        output.extend_from_slice(item.key.as_bytes());
                    }
                }
            }
            4 => {
                self.close(output);
                output.extend_from_slice(b"\x18n");
            }
            0 | 3 | 20 => self.close(output),
            b'_' | b'a'..=b'z' | b'A'..=b'Z' if self.query.len() < 32 => {
                self.query.push(char::from(key.to_ascii_lowercase()));
                self.index = 0;
            }
            _ => {}
        }
    }

    pub fn draw(&self, frame: &mut String, rows: usize, cols: usize) {
        let matches = self.matches();
        let visible = rows.saturating_sub(4).clamp(1, 6);
        let start = self.index.saturating_sub(visible - 1);
        let top = rows.saturating_sub(visible + 2).max(1);
        let width = cols.saturating_sub(4).min(84);
        let left = (cols - width) / 2 + 1;
        line(
            frame,
            top,
            left,
            width,
            "\x1b[1;97;44m",
            &format!(
                " PA · 字段提示   {}   {}/{}",
                self.query,
                self.index + usize::from(!matches.is_empty()),
                matches.len()
            ),
        );
        for i in 0..visible {
            let index = start + i;
            let text = match matches.get(index) {
                Some(item) => format!(" {:<20} {}", item.key, item.detail),
                None if index == 0 => " 无匹配字段".to_string(),
                _ => String::new(),
            };
            line(
                frame,
                top + i + 1,
                left,
                width,
                if index == self.index {
                    "\x1b[0;30;106m"
                } else {
                    "\x1b[0;97;100m"
                },
                &text,
            );
        }
        line(
            frame,
            top + visible + 1,
            left,
            width,
            "\x1b[0;97;44m",
            " ↑↓ 选择   Enter 字段名   Tab 键值对   Esc 取消",
        );
    }
}
