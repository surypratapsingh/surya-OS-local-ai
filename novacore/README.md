# NovaCore — local talking companion runtime

NovaCore is the beginning of NOVA's talking model layer. It intentionally does
not ship a model, download weights, make network requests, or control a device.
It gives an owner-supplied local model a truthful persona, explicit text memory,
and a narrow future path to capabilities and signed update review.

## What this is now

- A standard-library Python 3.11+ command-line runtime.
- A local subprocess adapter for a model runner such as `llama.cpp`.
- An owner-approved text memory store.
- A `STUB` hardware event outbox with no physical adapter.
- An update-proposal writer; proposals are never applied.
- (N1) Commands by chat: an optional `[router]` model call proposes one listed
  desktop action (off by default; NOVA's own model has not met its gate),
  such as opening an application or a file from your folders,
  media and volume keys, locking the screen, the time, a timer, or saving a
  note. Actions run only through the capability broker, by the rules in
  [SCOPE.md](SCOPE.md), after your typed `yes` where confirmation applies.
  Voice comes in N2.
- (N3b) A second opinion: with a `[second_router]`, NOVA acts only if two
  different models give the same action. Off by default; measured in
  [../docs/local-models.md](../docs/local-models.md).
- (N7, `[desktop] pc_control = true`) PC control: how the computer is doing
  (CPU, memory, disk, battery), an exact volume level, websites you list by
  name, closing an app you list and deleting your old temp files. The last
  two always wait for your typed yes. Quick commands such as "set the volume
  to 40" work without any model. Ideas credited to OpenUltron in the top
  README.
- (N7b, Windows, with `pc_control`) Clicking and typing inside the apps you
  list: "what can I click in notepad", "click Bold in notepad", "type Hello
  into notepad". A click on anything named like delete, send, pay, OK, save or
  close waits for your typed yes. NOVA types at the cursor, never presses Enter
  and never types into a password box. Tested on a real Windows desktop by
  `.github/workflows/pc-control-windows.yml`.

## What this is not

- Model weights, a trainer, a voice-recognition engine, a text-to-speech engine,
  or a hardware driver.
- A general shell agent or a self-modifying OS. The desktop bridge runs a
  fixed list of narrow actions; it has no shell and no "run this command".
- Evidence that a selected model is emotional, conscious, or human. NovaCore
  aims to sound warm and considerate without making false claims about feelings.

## Run

Copy `config.example.toml` to a private `config.toml`, then set the command to
your installed local model runner. The `{prompt_file}` token must be an argument
of that command.

```powershell
$env:PYTHONPATH = "novacore/src"
& "C:\path\to\python.exe" -m novacore --config novacore/config.toml
```

Use `/help` in the prompt for local commands. `/remember` is the only command
that persists a note. With `[learning] enabled = true` (N4d, off by default),
`/teach` and your yes or no to a proposed action also keep a lesson (your words
and the action) in `lessons.jsonl`; `/lessons` lists them.
`/propose-update` writes a review document only. Runtime
state is created under the configured `data/` directory and is ignored by Git.

## Use NOVA from an MCP app (N6)

`python -m novacore --config CONFIG --mcp` makes NOVA an MCP server on stdin and
stdout. An app that speaks MCP starts it and may call only the actions listed
in the `[mcp]` table of `CONFIG`. NOVA's broker checks each call and records it
in `mcp-events.jsonl`. Many apps take a JSON entry like the one below. Its exact
place and format depend on the app. UNVERIFIED: no MCP app was run with it here.

```json
{
  "mcpServers": {
    "nova": {
      "command": "C:/Python313/python.exe",
      "args": ["-m", "novacore", "--config", "C:/nova/novacore/config.toml", "--mcp"],
      "env": {"PYTHONPATH": "C:/nova/novacore/src"}
    }
  }
}
```

An app running a model on this computer keeps NOVA offline. A cloud AI app
would send NOVA instructions from outside and receive every result. Read
`docs/threat-model.md` T31 first.

## Study

Build `mathd-cli` once (`cd mathd && cargo build --release --bin mathd-cli`),
then in the prompt:

```text
/study novacore/packs/calculus-starter.jsonl
/answer d1 x^2
/answer e1 2, 3
/score
```

Each answer is checked by `mathd-cli` (integrals, identities, equations and
factorisations). If `mathd-cli` is missing, the answer is logged as a demand
and no verdict is guessed. Answers stay in RAM for the session.

## Test

```powershell
$env:PYTHONPATH = "novacore/src"
& "C:\path\to\python.exe" -m unittest discover -s novacore/tests -v
```

See [WORK_ORDER.md](WORK_ORDER.md), [SCOPE.md](SCOPE.md),
[DECISIONS.md](DECISIONS.md), and [VALIDATION.md](VALIDATION.md) for the exact
scope, decisions, and evidence.
