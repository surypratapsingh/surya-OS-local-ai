//! NOVA listener (work order N2, K6-21): TinyASR, offline, as one program without
//! Node.js. Prints each finished sentence on its own line, for novacore's voice.py.
//! The audio stays in this process; nothing is written to disk.
//!
//!   tinyasr-listen MODELS          listen to the default microphone (arecord)
//!   tinyasr-listen MODELS FILE     read 16 kHz mono s16le audio from FILE; `-` is stdin
//!
//! MODELS is the folder with en-ru-uk.tzf and silero_vad.onnx (get-tinyasr.sh).

use std::cell::Cell;
use std::io::{self, Read, Write};
use std::process::{Command, Stdio};
use tinyasr::{Event, Files, Models, Options, Session, Word};

/// Samples given to the engine at a time: 0.2 s.
const STEP: usize = 3200;
/// A pause longer than this (s) starts a new line. The engine can commit two
/// utterances at once; without this, other people's talk would run into a command.
const PAUSE: f32 = 1.0;

/// Words as lines: one space between words unless the engine says they join.
fn lines(words: &[Word]) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    for (i, word) in words.iter().enumerate() {
        if i == 0 || word.start - words[i - 1].end > PAUSE {
            out.push(String::new());
        }
        let line = out.last_mut().expect("pushed above");
        if !word.join {
            line.push(' ');
        }
        line.push_str(&word.text);
    }
    out.iter()
        .map(|line| line.split_whitespace().collect::<Vec<_>>().join(" "))
        .filter(|line| !line.is_empty())
        .collect()
}

fn show(events: Vec<Event>) -> io::Result<()> {
    let mut out = io::stdout().lock();
    for event in events {
        if let Event::Commit(words) = event {
            for line in lines(&words) {
                writeln!(out, "{line}")?;
            }
        }
    }
    out.flush()
}

/// Fill `buffer` unless the audio ends first; returns the bytes read.
fn read_full(source: &mut dyn Read, buffer: &mut [u8]) -> io::Result<usize> {
    let mut n = 0;
    while n < buffer.len() {
        match source.read(&mut buffer[n..]) {
            Ok(0) => break,
            Ok(got) => n += got,
            Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
            Err(e) => return Err(e),
        }
    }
    Ok(n)
}

fn run(models: &str, audio: Option<&str>) -> Result<(), String> {
    let read = |name: &str| {
        let path = format!("{models}/{name}");
        std::fs::read(&path).map_err(|e| format!("{path}: {e}"))
    };
    let (asr, vad) = (read("en-ru-uk.tzf")?, read("silero_vad.onnx")?);
    let loaded = Models::load(Files {
        asr: &asr,
        vad: &vad,
    })?;
    drop((asr, vad)); // the engine keeps its own copy

    let mut microphone = None;
    let mut source: Box<dyn Read> = match audio {
        Some("-") => Box::new(io::stdin()),
        Some(path) => Box::new(std::fs::File::open(path).map_err(|e| format!("{path}: {e}"))?),
        None => {
            let mut child = Command::new("arecord")
                .args(["-q", "-t", "raw", "-f", "S16_LE", "-r", "16000", "-c", "1"])
                .stdin(Stdio::null())
                .stdout(Stdio::piped())
                .spawn()
                .map_err(|e| format!("microphone: arecord: {e}"))?;
            let pipe = child.stdout.take().expect("piped above");
            microphone = Some(child);
            Box::new(pipe)
        }
    };

    // The engine also writes live text that changes while someone speaks. NOVA
    // wants finished sentences only, and the engine leaves the live text out on a
    // computer that cannot keep up. So this clock says that every step takes 2 s: a
    // third of the work, and the text does not depend on the computer's speed.
    let time = Cell::new(0.0);
    let clock = move || {
        time.set(time.get() + 2.0);
        time.get()
    };
    // Beam 2: the lightest setting that uses hint words; without them "Hey Nova"
    // is heard as "Heinova".
    let options = Options {
        clock: Some(Box::new(clock)),
        beam: 2,
        ..Options::default()
    };
    let mut session = Session::new(&loaded, "en", options)?;
    session.set_context(
        &[("Nova", 2.0), ("Hey Nova. Nova, open.", 1.0)],
        tinyasr::DEFAULT_CONTEXT_SCORE,
    );

    let mut bytes = vec![0u8; STEP * 2];
    loop {
        let n = read_full(&mut *source, &mut bytes).map_err(|e| format!("audio: {e}"))?;
        let samples: Vec<f32> = bytes[..n]
            .chunks_exact(2)
            .map(|b| f32::from(i16::from_le_bytes([b[0], b[1]])) / 32768.0)
            .collect();
        show(session.push(&samples)).map_err(|e| format!("output: {e}"))?;
        if n < bytes.len() {
            break;
        }
    }
    show(session.finish()).map_err(|e| format!("output: {e}"))?;
    match microphone.map(|mut child| child.wait()) {
        None => Ok(()),
        Some(status) => Err(format!("microphone: arecord stopped ({status:?})")),
    }
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let args: Vec<&str> = args.iter().map(String::as_str).collect();
    let done = match args[..] {
        [models] => run(models, None),
        [models, audio] => run(models, Some(audio)),
        _ => Err("usage: tinyasr-listen MODELS [FILE | -]".into()),
    };
    if let Err(why) = done {
        eprintln!("tinyasr-listen: {why}");
        std::process::exit(1);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn word(text: &str, start: f32, end: f32, join: bool) -> Word {
        Word {
            text: text.into(),
            start,
            end,
            join,
        }
    }

    /// The case of test_voice.py's TinyAsrListenerTests.
    #[test]
    fn a_long_pause_ends_the_line() {
        let words = [
            word("Go", 0.0, 0.2, false),
            word("home.", 0.3, 0.6, false),
            word("Nova,", 2.1, 2.4, false),
            word("it", 3.3, 3.4, false),
            word("'s", 3.4, 3.5, true),
            word("\nlate", 3.6, 3.9, false),
        ];
        assert_eq!(lines(&words), ["Go home.", "Nova, it's late"]);
    }
}
