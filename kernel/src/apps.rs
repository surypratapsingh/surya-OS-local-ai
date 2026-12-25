//! N8: NOVA OS's first apps: notes, a calculator and settings.
//!
//! Each app has its own screen (a title bar from `Console::header`) and is
//! run by plain shell commands, so NOVA AI can drive it over COM1 the same
//! way the owner types it. Everything lives in fixed static storage: there
//! is no allocator in the kernel, and nothing here survives a reboot.
//!
//! Commands (one line each, as typed at `nova>`):
//!   apps                      list the apps
//!   home                      the home screen
//!   notes                     the notes screen with every note
//!   note add TEXT             add a note (1..=60 printable characters)
//!   note del N                delete note N
//!   note clear                delete every note
//!   calc EXPR                 the calculator screen with EXPR's value
//!   settings                  the settings screen
//!   set name TEXT             the name NOVA greets (1..=24 characters)
//!   set tz +HH:MM             the local time offset `time` adds
//!   timer N                   a timer of N seconds (1..=3600) that runs in
//!                             the background while other apps are used
//!   timer stop                stop it
//!   tasks                     what is running in the background
//!
//! Multitasking, first piece: the shell loop gives every background task a
//! turn between keystrokes (cooperative). The timer is the first such task;
//! it counts down on the status bar and announces `timer: done` on its own
//! line, whatever screen is up. Apps are not separate processes yet.
//!
//! Output lines meant for NOVA AI start with a fixed word (`note`, `notes:`,
//! `calc:`, `set:`, `name:`, `tz:`) so its parser never has to guess.

use crate::console::Console;

pub const MAX_NOTES: usize = 20;
pub const NOTE_LEN: usize = 60;
pub const NAME_LEN: usize = 24;

struct Notes {
    text: [[u8; NOTE_LEN]; MAX_NOTES],
    len: [u8; MAX_NOTES],
    count: usize,
}

struct Settings {
    name: [u8; NAME_LEN],
    name_len: usize,
    /// Local offset from UTC in minutes; None until the owner sets one.
    tz_minutes: Option<i32>,
}

static mut NOTES: Notes = Notes {
    text: [[0; NOTE_LEN]; MAX_NOTES],
    len: [0; MAX_NOTES],
    count: 0,
};
static mut SETTINGS: Settings = Settings {
    name: [0; NAME_LEN],
    name_len: 0,
    tz_minutes: None,
};

// The shell is the only caller and runs on one CPU with no interrupts, so
// these accessors never overlap.
fn notes() -> &'static mut Notes {
    unsafe { &mut *core::ptr::addr_of_mut!(NOTES) }
}

fn settings() -> &'static mut Settings {
    unsafe { &mut *core::ptr::addr_of_mut!(SETTINGS) }
}

fn printable(s: &str) -> bool {
    s.bytes().all(|b| (0x20..=0x7E).contains(&b))
}

fn put_u64(con: &mut Console, v: u64) {
    let mut buf = [0u8; 20];
    let mut i = buf.len();
    let mut n = v;
    loop {
        i -= 1;
        buf[i] = b'0' + (n % 10) as u8;
        n /= 10;
        if n == 0 {
            break;
        }
    }
    con.puts(core::str::from_utf8(&buf[i..]).unwrap_or("?"));
}

fn put_i64(con: &mut Console, v: i64) {
    if v < 0 {
        con.put(b'-');
    }
    put_u64(con, v.unsigned_abs());
}

fn put_two(con: &mut Console, v: u32) {
    con.put(b'0' + (v / 10 % 10) as u8);
    con.put(b'0' + (v % 10) as u8);
}

fn put_offset(con: &mut Console, minutes: i32) {
    con.put(if minutes < 0 { b'-' } else { b'+' });
    let m = minutes.unsigned_abs();
    put_two(con, m / 60);
    con.put(b':');
    put_two(con, m % 60);
}

/// The local offset set with `set tz`, if any.
pub fn tz_minutes() -> Option<i32> {
    settings().tz_minutes
}

/// `local: HH:MM:SS (+HH:MM)` for a UTC time of day, when a zone is set.
pub fn put_local_time(con: &mut Console, hour: u32, minute: u32, second: u32) {
    if let Some(tz) = tz_minutes() {
        let day = 24 * 60;
        let utc = hour as i32 * 60 + minute as i32;
        let total = utc + tz;
        let local = total.rem_euclid(day);
        con.puts("local: ");
        put_two(con, (local / 60) as u32);
        con.put(b':');
        put_two(con, (local % 60) as u32);
        con.put(b':');
        put_two(con, second);
        con.puts(" (");
        put_offset(con, tz);
        con.put(b')');
        if total >= day {
            con.puts(" next day");
        } else if total < 0 {
            con.puts(" previous day");
        }
        con.put(b'\n');
    }
}

struct Timer {
    active: bool,
    seconds: u32,
    deadline: u64,
    shown: u64,
}

static mut TIMER: Timer = Timer {
    active: false,
    seconds: 0,
    deadline: 0,
    shown: u64::MAX,
};
static mut TICKS: u32 = 0;

fn timer() -> &'static mut Timer {
    unsafe { &mut *core::ptr::addr_of_mut!(TIMER) }
}

fn now() -> Option<u64> {
    crate::rtc::read_datetime().ok().map(|dt| dt.epoch())
}

/// One turn for the background tasks; the shell calls this on every pass of
/// its input loop. Returns true when it printed a line, so the shell can
/// show its prompt and the half-typed line again.
pub fn tick(con: &mut Console) -> bool {
    let t = timer();
    if !t.active {
        return false;
    }
    // Reading the RTC is slow; look about every few thousand passes.
    let ticks = unsafe { &mut *core::ptr::addr_of_mut!(TICKS) };
    *ticks = ticks.wrapping_add(1);
    if *ticks % 4096 != 0 {
        return false;
    }
    let Some(now) = now() else { return false };
    if now >= t.deadline {
        t.active = false;
        con.draw_status("timer: done");
        con.puts("\ntimer: done (");
        put_u64(con, t.seconds as u64);
        con.puts(" s)\n");
        return true;
    }
    let left = t.deadline - now;
    if left != t.shown {
        t.shown = left;
        let mut buf = [0u8; 32];
        let n = render_left(left, &mut buf);
        con.draw_status(core::str::from_utf8(&buf[..n]).unwrap_or("timer"));
    }
    false
}

fn render_left(left: u64, buf: &mut [u8; 32]) -> usize {
    let head = b"timer: ";
    buf[..head.len()].copy_from_slice(head);
    let mut i = head.len();
    let mut digits = [0u8; 20];
    let mut d = digits.len();
    let mut n = left;
    loop {
        d -= 1;
        digits[d] = b'0' + (n % 10) as u8;
        n /= 10;
        if n == 0 {
            break;
        }
    }
    for &c in &digits[d..] {
        buf[i] = c;
        i += 1;
    }
    for &c in b" s left" {
        buf[i] = c;
        i += 1;
    }
    i
}

fn timer_command(arg: &str, con: &mut Console) {
    let t = timer();
    if arg == "stop" {
        if t.active {
            t.active = false;
            con.draw_status("timer: stopped");
            con.puts("timer: stopped\n");
        } else {
            con.puts("timer: none running\n");
        }
        return;
    }
    let seconds = if !arg.is_empty() && arg.len() <= 4 && arg.bytes().all(|b| b.is_ascii_digit()) {
        arg.bytes().fold(0u32, |v, b| v * 10 + (b - b'0') as u32)
    } else {
        0
    };
    if seconds == 0 || seconds > 3600 {
        con.puts("timer: give whole seconds from 1 to 3600 (timer 90)\n");
        return;
    }
    let Some(now) = now() else {
        con.puts("timer: the clock is not readable, so no timer\n");
        return;
    };
    t.active = true;
    t.seconds = seconds;
    t.deadline = now + seconds as u64;
    t.shown = u64::MAX;
    con.puts("timer: started ");
    put_u64(con, seconds as u64);
    con.puts(" s\n");
}

fn tasks(con: &mut Console) {
    let t = timer();
    con.puts("tasks: shell");
    if t.active {
        con.puts(", timer (");
        match now() {
            Some(now) if now < t.deadline => put_u64(con, t.deadline - now),
            _ => con.put(b'0'),
        }
        con.puts(" s left)");
    }
    con.put(b'\n');
}

/// Handle an app command. Returns false when `name` is not one of ours.
pub fn dispatch(name: &str, arg: &str, con: &mut Console) -> bool {
    match name {
        "apps" => con.puts("apps: notes calc settings timer\n"),
        "home" => home(con),
        "notes" => notes_screen(con),
        "note" => note(arg, con),
        "calc" => calc_screen(arg, con),
        "settings" => settings_screen(con),
        "set" => set(arg, con),
        "timer" => timer_command(arg, con),
        "tasks" => tasks(con),
        _ => return false,
    }
    true
}

fn home(con: &mut Console) {
    con.header("NOVA OS - Home");
    let s = settings();
    if s.name_len > 0 {
        con.puts("Hello, ");
        con.puts(core::str::from_utf8(&s.name[..s.name_len]).unwrap_or("?"));
        con.puts(".\n");
    } else {
        con.puts("Hello.\n");
    }
    con.puts("apps: notes calc settings timer\n");
    con.puts("Say a command to NOVA AI, or type one here. `help` lists them.\n");
}

fn notes_screen(con: &mut Console) {
    con.header("Notes");
    list_notes(con);
    con.puts("  note add TEXT | note del N | note clear | home\n");
}

fn list_notes(con: &mut Console) {
    let n = notes();
    con.puts("notes: ");
    put_u64(con, n.count as u64);
    con.put(b'\n');
    for i in 0..n.count {
        con.puts("note ");
        put_u64(con, i as u64 + 1);
        con.puts(": ");
        con.puts(core::str::from_utf8(&n.text[i][..n.len[i] as usize]).unwrap_or("?"));
        con.put(b'\n');
    }
}

fn note(arg: &str, con: &mut Console) {
    let (verb, rest) = match arg.split_once(' ') {
        Some((v, r)) => (v, r.trim()),
        None => (arg, ""),
    };
    let n = notes();
    match verb {
        "add" => {
            if rest.is_empty() {
                con.puts("note: nothing to add (note add TEXT)\n");
            } else if rest.len() > NOTE_LEN || !printable(rest) {
                con.puts("note: too long or not plain text (60 characters at most)\n");
            } else if n.count == MAX_NOTES {
                con.puts("note: notes are full (20); delete one first\n");
            } else {
                let i = n.count;
                n.text[i][..rest.len()].copy_from_slice(rest.as_bytes());
                n.len[i] = rest.len() as u8;
                n.count += 1;
                con.header("Notes");
                con.puts("note added: ");
                put_u64(con, n.count as u64);
                con.put(b'\n');
                list_notes(con);
            }
        }
        "del" => match parse_index(rest, n.count) {
            Some(i) => {
                n.text.copy_within(i + 1..n.count, i);
                n.len.copy_within(i + 1..n.count, i);
                n.count -= 1;
                con.header("Notes");
                con.puts("note deleted: ");
                put_u64(con, i as u64 + 1);
                con.put(b'\n');
                list_notes(con);
            }
            None => {
                con.puts("note: no note with that number (");
                put_u64(con, n.count as u64);
                con.puts(" notes)\n");
            }
        },
        "clear" => {
            n.count = 0;
            con.header("Notes");
            con.puts("notes cleared\n");
            list_notes(con);
        }
        _ => con.puts("note: use note add TEXT, note del N or note clear\n"),
    }
}

fn parse_index(s: &str, count: usize) -> Option<usize> {
    if s.is_empty() || s.len() > 3 || !s.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let mut v = 0usize;
    for b in s.bytes() {
        v = v * 10 + (b - b'0') as usize;
    }
    if v >= 1 && v <= count {
        Some(v - 1)
    } else {
        None
    }
}

fn settings_screen(con: &mut Console) {
    con.header("Settings");
    show_settings(con);
    con.puts("  set name TEXT | set tz +HH:MM | home\n");
}

fn show_settings(con: &mut Console) {
    let s = settings();
    con.puts("name: ");
    if s.name_len > 0 {
        con.puts(core::str::from_utf8(&s.name[..s.name_len]).unwrap_or("?"));
    } else {
        con.puts("(not set)");
    }
    con.put(b'\n');
    con.puts("tz: ");
    match s.tz_minutes {
        Some(m) => put_offset(con, m),
        None => con.puts("(not set)"),
    }
    con.put(b'\n');
}

fn set(arg: &str, con: &mut Console) {
    let (key, value) = match arg.split_once(' ') {
        Some((k, v)) => (k, v.trim()),
        None => (arg, ""),
    };
    let s = settings();
    match key {
        "name" => {
            if value.is_empty() || value.len() > NAME_LEN || !printable(value) {
                con.puts("set: a name is 1 to 24 plain characters\n");
                return;
            }
            s.name[..value.len()].copy_from_slice(value.as_bytes());
            s.name_len = value.len();
        }
        "tz" => {
            match parse_offset(value) {
                Some(m) => s.tz_minutes = Some(m),
                None => {
                    con.puts("set: tz is +HH:MM or -HH:MM, from -12:00 to +14:00, minutes 00 15 30 or 45\n");
                    return;
                }
            }
        }
        _ => {
            con.puts("set: use set name TEXT or set tz +HH:MM\n");
            return;
        }
    }
    con.header("Settings");
    con.puts("set: ");
    con.puts(key);
    con.puts(" saved\n");
    show_settings(con);
}

/// `+05:30` -> 330. Real zones only: -12:00..=+14:00, quarter hours.
fn parse_offset(s: &str) -> Option<i32> {
    let b = s.as_bytes();
    if b.len() != 6 || b[3] != b':' {
        return None;
    }
    let sign = match b[0] {
        b'+' => 1,
        b'-' => -1,
        _ => return None,
    };
    let digit = |c: u8| {
        if c.is_ascii_digit() {
            Some((c - b'0') as i32)
        } else {
            None
        }
    };
    let h = digit(b[1])? * 10 + digit(b[2])?;
    let m = digit(b[4])? * 10 + digit(b[5])?;
    if m % 15 != 0 || m >= 60 {
        return None;
    }
    let total = sign * (h * 60 + m);
    if !(-12 * 60..=14 * 60).contains(&total) {
        return None;
    }
    Some(total)
}

fn calc_screen(expr: &str, con: &mut Console) {
    con.header("Calculator");
    if expr.is_empty() {
        con.puts("calc: nothing to work out (calc 12*(3+4))\n");
        return;
    }
    con.puts(expr);
    con.put(b'\n');
    match eval(expr) {
        Ok(v) => {
            con.puts("calc: ");
            put_i64(con, v);
            con.put(b'\n');
        }
        Err(e) => {
            con.puts("calc error: ");
            con.puts(e.text());
            con.put(b'\n');
        }
    }
}

#[derive(Debug, PartialEq)]
pub enum CalcError {
    Syntax,
    DivideByZero,
    TooBig,
    TooDeep,
}

impl CalcError {
    fn text(&self) -> &'static str {
        match self {
            CalcError::Syntax => "not a sum I can read",
            CalcError::DivideByZero => "divide by zero",
            CalcError::TooBig => "number too big",
            CalcError::TooDeep => "too many brackets",
        }
    }
}

/// Whole-number arithmetic: + - * / % and brackets, the usual precedence,
/// left to right, unary minus. Division truncates toward zero, and the
/// remainder takes the sign of the left side (Rust's i64 rules). Every step
/// is checked, so an overflow is an error, never a wrong answer.
pub fn eval(expr: &str) -> Result<i64, CalcError> {
    let mut p = Parser {
        s: expr.as_bytes(),
        i: 0,
        depth: 0,
    };
    let v = p.sum()?;
    p.space();
    if p.i != p.s.len() {
        return Err(CalcError::Syntax);
    }
    Ok(v)
}

struct Parser<'a> {
    s: &'a [u8],
    i: usize,
    depth: u32,
}

const MAX_DEPTH: u32 = 32;

impl<'a> Parser<'a> {
    fn space(&mut self) {
        while self.i < self.s.len() && self.s[self.i] == b' ' {
            self.i += 1;
        }
    }

    fn peek(&mut self) -> Option<u8> {
        self.space();
        self.s.get(self.i).copied()
    }

    fn sum(&mut self) -> Result<i64, CalcError> {
        let mut v = self.product()?;
        while let Some(op @ (b'+' | b'-')) = self.peek() {
            self.i += 1;
            let r = self.product()?;
            v = if op == b'+' {
                v.checked_add(r)
            } else {
                v.checked_sub(r)
            }
            .ok_or(CalcError::TooBig)?;
        }
        Ok(v)
    }

    fn product(&mut self) -> Result<i64, CalcError> {
        let mut v = self.unary()?;
        while let Some(op @ (b'*' | b'/' | b'%')) = self.peek() {
            self.i += 1;
            let r = self.unary()?;
            v = match op {
                b'*' => v.checked_mul(r).ok_or(CalcError::TooBig)?,
                _ if r == 0 => return Err(CalcError::DivideByZero),
                b'/' => v.checked_div(r).ok_or(CalcError::TooBig)?,
                _ => v.checked_rem(r).ok_or(CalcError::TooBig)?,
            };
        }
        Ok(v)
    }

    fn unary(&mut self) -> Result<i64, CalcError> {
        if self.peek() == Some(b'-') {
            self.i += 1;
            self.enter()?;
            let v = self.unary()?;
            self.depth -= 1;
            return v.checked_neg().ok_or(CalcError::TooBig);
        }
        self.atom()
    }

    fn enter(&mut self) -> Result<(), CalcError> {
        self.depth += 1;
        if self.depth > MAX_DEPTH {
            Err(CalcError::TooDeep)
        } else {
            Ok(())
        }
    }

    fn atom(&mut self) -> Result<i64, CalcError> {
        match self.peek() {
            Some(b'(') => {
                self.i += 1;
                self.enter()?;
                let v = self.sum()?;
                self.depth -= 1;
                if self.peek() != Some(b')') {
                    return Err(CalcError::Syntax);
                }
                self.i += 1;
                Ok(v)
            }
            Some(c) if c.is_ascii_digit() => {
                let mut v: i64 = 0;
                while let Some(&d) = self.s.get(self.i) {
                    if !d.is_ascii_digit() {
                        break;
                    }
                    v = v
                        .checked_mul(10)
                        .and_then(|x| x.checked_add((d - b'0') as i64))
                        .ok_or(CalcError::TooBig)?;
                    self.i += 1;
                }
                Ok(v)
            }
            _ => Err(CalcError::Syntax),
        }
    }
}
