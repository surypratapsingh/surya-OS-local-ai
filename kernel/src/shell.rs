//! The K2 shell: line editing on the console, a handful of commands, and the
//! self-test exit path used by CI. Commands: help, clear, mem, ver, reboot,
//! halt, novatest; N8 adds the apps in `apps.rs` and input over COM1.

use crate::console::Console;
use crate::keyboard::Keyboard;
use crate::limine;
use crate::ports::outb;
use crate::qemu_exit;

const LINE_MAX: usize = 96;

pub fn run_headless(reason: &str) -> ! {
    sprintln!("NOVA: {} — continuing serial-only; halting.", reason);
    loop {
        unsafe {
            core::arch::asm!("cli; hlt", options(nomem, nostack, preserves_flags));
        }
    }
}

/// The shell never returns. Polling loop spins (no interrupts configured yet).
pub fn run(kb: &mut Keyboard, mut con: Console, autotest: bool) -> ! {
    crate::console::set_active_console(&mut con);
    con.puts("NOVA Nucleus K3 console. Type `help`.\n");
    let mut line = [0u8; LINE_MAX];
    let mut len = 0usize;
    print_prompt(&mut con);

    if autotest {
        // CI mode: the boot itself is the test; exit cleanly without input.
        sprintln!("NOVA_SELFTEST_OK");
        qemu_exit::success();
    }

    // N8: NOVA AI types into this same line editor over COM1. A serial CR,
    // or an LF not right after a CR, is Enter; DEL is backspace; Ctrl-C
    // cancels the line like Esc.
    let mut last_serial_cr = false;
    loop {
        let typed = match kb.poll() {
            Some(ev) => ev.ch,
            None => match crate::serial::try_recv() {
                Some(b) => {
                    let after_cr = last_serial_cr;
                    last_serial_cr = b == b'\r';
                    match b {
                        b'\r' => Some(b'\r'),
                        b'\n' if after_cr => None,
                        b'\n' => Some(b'\r'),
                        0x7F => Some(0x08),
                        0x03 => Some(0x1B),
                        other => Some(other),
                    }
                }
                None => None,
            },
        };
        if let Some(ch) = typed {
            match ch {
                b'\r' => {
                    con.put(b'\n');
                    let mut cmd = [0u8; LINE_MAX];
                    cmd[..len].copy_from_slice(&line[..len]);
                    dispatch(&cmd[..len], &mut con);
                    len = 0;
                    print_prompt(&mut con);
                }
                0x08 => {
                    if len > 0 {
                        len -= 1;
                        con.put(0x08);
                    }
                }
                0x1B => {
                    // Cancel the current line.
                    if len > 0 {
                        con.puts("^C\n");
                        len = 0;
                        print_prompt(&mut con);
                    }
                }
                b'\t' => {}
                0x20..=0x7E if len < LINE_MAX => {
                    line[len] = ch;
                    len += 1;
                    con.put(ch);
                }
                _ => {}
            }
        } else if crate::apps::tick(&mut con) {
            // A background task printed a line: show the prompt and
            // whatever was half typed again.
            print_prompt(&mut con);
            con.puts(core::str::from_utf8(&line[..len]).unwrap_or(""));
        } else {
            core::hint::spin_loop();
        }
    }
}

fn print_prompt(con: &mut Console) {
    con.puts("nova> ");
}

fn dispatch(cmd: &[u8], con: &mut Console) {
    let cmd_str = core::str::from_utf8(cmd).unwrap_or("");
    let cmd_trimmed = cmd_str.trim();
    let (name, arg) = match cmd_trimmed.split_once(' ') {
        Some((n, a)) => (n, a.trim()),
        None => (cmd_trimmed, ""),
    };
    match name {
        "" => {}
        "help" => {
            con.puts("commands: help clear mem time ver reboot halt\n");
            con.puts("apps: home notes note calc settings set timer tasks apps\n");
            con.puts("  mem     physical memory map summary\n");
            con.puts("  time    wall clock from the CMOS RTC (UTC)\n");
            con.puts("  novatest also accepted under CI\n");
        }
        "time" => {
            // The rendered string comes from rtc::render_datetime, whose
            // exact shape (19 chars, 'T' separator, zero-padded digits) is
            // asserted by the rtc gate's render check — the shell adds
            // only the "utc: " prefix, so the verb's formatting is
            // covered by that existing gate, not by shell-side code.
            match crate::rtc::read_datetime() {
                Ok(dt) => {
                    let mut buf = [0u8; 32];
                    let n = crate::rtc::render_datetime(&dt, &mut buf);
                    if n == 0 {
                        con.puts("time: render buffer too small\n");
                    } else {
                        con.puts("utc: ");
                        con.puts(core::str::from_utf8(&buf[..n]).unwrap_or("?"));
                        con.put(b'\n');
                        crate::apps::put_local_time(con, dt.hour, dt.minute, dt.second);
                    }
                }
                Err(e) => {
                    con.puts("time: RTC unavailable\n");
                    let reason = match e {
                        crate::rtc::RtcError::NoPower => "CMOS status D: no valid power",
                        crate::rtc::RtcError::UpdateStuck => "UIP never cleared",
                        crate::rtc::RtcError::Unstable => "registers unstable across reads",
                    };
                    con.puts("  ");
                    con.puts(reason);
                    con.put(b'\n');
                }
            }
        }
        "clear" => con.clear(),
        "ver" => {
            con.puts(concat!(
                "nucleus ",
                env!("CARGO_PKG_VERSION"),
                " (K3a) x86-64, Limine boot protocol rev 3\n"
            ));
        }
        "mem" => {
            let mut usable: u64 = 0;
            let mut total: u64 = 0;
            let mut entries: u32 = 0;
            limine::for_each_memmap_entry(|e| {
                entries += 1;
                total += e.length;
                if e.ty == limine::MEMMAP_USABLE {
                    usable += e.length;
                }
            });
            con_puts_u64(con, "entries: ", entries as u64);
            con.put(b'\n');
            con_puts_u64(con, "usable:  ", usable / 1024);
            con.puts(" KiB\n");
            con_puts_u64(con, "total:   ", total / 1024);
            con.puts(" KiB\n");
            if !arg.is_empty() && arg == "all" {
                limine::for_each_memmap_entry(|e| {
                    con.puts("  ");
                    print_hex(con, e.base);
                    con.puts(" +");
                    print_hex(con, e.length);
                    con.puts(" ");
                    con.puts(limine::memmap_type_name(e.ty));
                    con.put(b'\n');
                });
            }
        }
        "reboot" => {
            con.puts("rebooting...\n");
            sprintln!("NOVA: reboot requested");
            // 8042 pulse reset.
            outb(0x64, 0xFE);
            loop {
                unsafe {
                    core::arch::asm!("cli; hlt", options(nomem, nostack, preserves_flags));
                }
            }
        }
        "halt" => {
            con.puts("halted.\n");
            sprintln!("NOVA_HALT");
            loop {
                unsafe {
                    core::arch::asm!("cli; hlt", options(nomem, nostack, preserves_flags));
                }
            }
        }
        "novatest" => {
            sprintln!("NOVA_SELFTEST_OK");
            qemu_exit::success();
        }
        other if crate::apps::dispatch(other, arg, con) => {}
        other => {
            con.puts("unknown command: ");
            con.puts(other);
            con.puts(" (try help)\n");
        }
    }
}

fn con_puts_u64(con: &mut Console, prefix: &str, v: u64) {
    con.puts(prefix);
    let mut buf = [0u8; 20];
    let mut i = buf.len();
    let mut v = v;
    if v == 0 {
        con.puts("0");
        return;
    }
    while v > 0 {
        i -= 1;
        buf[i] = b'0' + (v % 10) as u8;
        v /= 10;
    }
    con.puts(core::str::from_utf8(&buf[i..]).unwrap_or("?"));
}

fn print_hex(con: &mut Console, v: u64) {
    con.puts("0x");
    let mut started = false;
    let mut shift = 60;
    loop {
        let nib = (v >> shift) & 0xF;
        if nib != 0 || shift == 0 || started {
            started = true;
            con.put(if nib < 10 {
                b'0' + nib as u8
            } else {
                b'a' + (nib - 10) as u8
            });
        }
        if shift == 0 {
            break;
        }
        shift -= 4;
    }
}
