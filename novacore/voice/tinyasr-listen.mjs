// NOVA listener for Linux (work order N2): TinyASR, offline. Needs Node.js 20+ and
// arecord (alsa-utils); get-tinyasr.sh fetches the engine and the English model.
// Prints each finished sentence on its own line; the audio stays in this process.
// In a terminal it also shows the live, still-changing text (stderr).
//
//   node tinyasr-listen.mjs            listen to the default microphone
//   node tinyasr-listen.mjs - < f.raw  read 16 kHz mono s16le audio from stdin
import { spawn } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

/** Words as one line: a space between words unless the engine says they join. */
export const text = words =>
  words.map(w => (w.join ? '' : ' ') + w.text).join('').replace(/\s+/g, ' ').trim();

/** One line per utterance: the engine can commit two at once, so a pause over 1 s
 *  splits them. Otherwise other people's talk would run into a command. */
export function lines(words) {
  const out = [];
  words.forEach((w, i) => {
    if (i === 0 || w.start - words[i - 1].end > 1) out.push([]);
    out.at(-1).push(w);
  });
  return out.map(text).filter(Boolean);
}

export function openSession(dir) {
  const wasm = new WebAssembly.Module(readFileSync(join(dir, 'tinyasr.wasm')));
  const x = new WebAssembly.Instance(wasm, { env: { now: () => performance.now() / 1000 } }).exports;
  const bytes = () => new Uint8Array(x.memory.buffer); // memory can grow: never keep this
  const put = b => { const p = x.tinyasr_alloc(b.length); bytes().set(b, p); return p; };
  const str = p => { const m = bytes(); return Buffer.from(m.subarray(p, m.indexOf(0, p))).toString(); };
  const err = put(new Uint8Array(512));
  const asr = readFileSync(join(dir, 'en-ru-uk.tzf')), vad = readFileSync(join(dir, 'silero_vad.onnx'));
  const a = put(asr), v = put(vad);
  const models = x.tinyasr_load(a, asr.length, v, vad.length, err, 512);
  x.tinyasr_dealloc(a, asr.length); x.tinyasr_dealloc(v, vad.length); // the engine keeps its own copy
  if (!models) throw new Error(str(err));
  // beam 2: the lightest setting that uses hint words; without them "Hey Nova" is heard as "Heinova"
  const session = x.tinyasr_session_new(models, put(Buffer.from('en\0')), x.tinyasr_clock(), 2, 0, err, 512);
  if (!session) throw new Error(str(err));
  x.tinyasr_session_set_context(session, put(Buffer.from('Nova\0')), put(Buffer.from('Hey Nova. Nova, open.\0')), 0, 0);
  return {
    push(s16) {
      const n = s16.length >> 1, p = x.tinyasr_alloc(n * 4), f = new Float32Array(x.memory.buffer, p, n);
      for (let i = 0; i < n; i++) f[i] = s16.readInt16LE(i * 2) / 32768;
      try { return JSON.parse(str(x.tinyasr_session_push(session, p, n))); } finally { x.tinyasr_dealloc(p, n * 4); }
    },
    finish: () => JSON.parse(str(x.tinyasr_session_finish(session))),
  };
}

function main() {
  const dir = process.env.NOVA_TINYASR_DIR || join(homedir(), '.local/share/tinyasr');
  const session = openSession(dir);
  const live = process.stderr.isTTY;
  const show = events => {
    for (const e of events) {
      if (e.type === 'commit') {
        if (live) process.stderr.write('\r\x1b[K');
        for (const line of lines(e.words)) process.stdout.write(line + '\n');
      } else if (live && e.type === 'partial') {
        process.stderr.write('\r\x1b[K' + text([...e.open, ...e.tail]).slice(1 - (process.stderr.columns || 80)));
      }
    }
  };

  let source = process.stdin;
  if (process.argv[2] !== '-') {
    const mic = spawn('arecord', ['-q', '-t', 'raw', '-f', 'S16_LE', '-r', '16000', '-c', '1'],
      { stdio: ['ignore', 'pipe', 'inherit'] });
    const failed = why => { console.error(`microphone: ${why}`); process.exitCode = 1; };
    mic.on('error', e => { failed(e.message); process.exit(1); });
    mic.on('exit', code => failed(`arecord stopped (status ${code})`));
    source = mic.stdout;
  }
  // Recognition blocks, so read and recognise in turns: audio waits in `queue`, not
  // in the microphone's small buffer, while a slow step runs.
  const STEP = 6400; // bytes: 0.2 s
  let queue = Buffer.alloc(0), ended = false, busy = false;
  const work = () => {
    busy = queue.length >= STEP;
    if (busy) {
      const part = queue.subarray(0, STEP);
      queue = queue.subarray(STEP);
      show(session.push(part));
      setImmediate(work);
    } else if (ended) {
      show(session.push(queue));
      show(session.finish());
    }
  };
  const wake = () => { if (!busy) { busy = true; setImmediate(work); } };
  source.on('data', d => { queue = Buffer.concat([queue, d]); wake(); });
  source.on('end', () => { ended = true; wake(); });
  process.stdout.on('error', () => process.exit(0)); // NOVA closed the pipe
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? '').href) main();
