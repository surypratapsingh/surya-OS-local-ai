// Run a wasm32-wasip1 test binary under node's built-in WASI (no extra packages).
// For hosts without a native linker, e.g. Windows without MSVC:
//   rustc --edition 2021 --target wasm32-wasip1 --test kernel/src/uaccess.rs -o build/uaccess-test.wasm
//   node tools/wasi-run.mjs build/uaccess-test.wasm --test-threads=1
// Exit code is the test binary's; a panic on wasm aborts, reported as 134.
import { readFileSync } from 'node:fs';
import { WASI } from 'node:wasi';
const wasi = new WASI({ version: 'preview1', args: ['uaccess-test', ...process.argv.slice(3)], env: {}, returnOnExit: true });
const mod = await WebAssembly.compile(readFileSync(process.argv[2]));
const inst = await WebAssembly.instantiate(mod, wasi.getImportObject());
let code;
try { code = wasi.start(inst); } catch (e) { console.error('wasm trap:', e.message); code = 134; }
process.exit(code);
