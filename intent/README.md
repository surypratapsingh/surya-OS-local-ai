# intent — NOVA's own command model (work order N4)

A small transformer encoder, written and trained from scratch, that reads the
owner's words and answers: chat, or one desktop action with its arguments
(v2, work order N4b: 17 action intents for 11 capabilities, including the N5
skills music.play and docs.create). It is the "router" of work order N1, made here instead of
downloaded. Trainer: std-only Rust (this crate). Runtime: stdlib Python
(`novacore/src/novacore/intent.py`). Both implement the specification below;
`novacore/tests/test_intent.py` checks that they agree.

It is not a chat model. Answering questions still needs an owner-supplied
language model (`docs/work-orders.md`, N3).

## Tokens

ASCII letters are lower-cased; a token is a maximal run of `a-z` and `0-9`.
Every other character, including every non-ASCII character, separates tokens.
So "Mom's birthday" is `mom`, `s`, `birthday`, and Devanagari text gives no
tokens: the model is English-only for now.

## Features

Position 0 is a summary position with the single feature `c:cls`. Each token
`w` then has the features `w:<w>` and `t:<g>` for every character trigram `g`
of `<w>` (with `<` and `>` added), in order. A feature's bucket is
FNV-1a-32 of its UTF-8 bytes, modulo 8192. A position's input vector is the
mean of its feature embeddings plus its position embedding. At most 64
positions (63 tokens); a longer line is not read (the runtime answers chat).

## Model

d = 48, 4 heads, feed-forward 96, 2 pre-norm layers, no attention mask
(an encoder). LayerNorm with biased variance and epsilon 1e-5. GELU, tanh
form. A final LayerNorm, then: intent logits from position 0 (18 classes,
order in `src/lib.rs` `INTENTS`), and tag logits for every token position
(13 BIO tags, `TAGS`). Loss: intent cross-entropy plus the mean tag
cross-entropy. 435,823 parameters (v1, N4: 14 intents, 11 tags, 435,529).

## Layout and file format

Parameters, in this order: embeddings (8192 x 48), positions (64 x 48); for
each layer: ln1 gain, ln1 bias, Wqkv (48 x 144), bqkv, Wo (48 x 48), bo,
ln2 gain, ln2 bias, W1 (48 x 96), b1, W2 (96 x 48), b2; then final gain and
bias, Wi (48 x 18), bi, Ws (48 x 13), bs. Matrices are row-major, input
index first. The file `model/nova-intent.bin` is the 8 bytes `NOVAINT1`,
nine little-endian u32 values (buckets, d, heads, ff, layers, max_len,
intents, tags, parameter count), then the parameters as little-endian f32.

## Training

`data/generate.py` (stdlib, seeded) writes `data/train.tsv` and
`data/dev.tsv` from templates (v6, N4g: 90,000 generated training lines, before
lines equal to a hand-written line are dropped; 60,000 before). AdamW (beta 0.9 / 0.999, weight decay 0.01 on
the weight matrices), peak rate 2e-3 after 300 warm-up steps, then linear
decay to a tenth, batch 32, 12 epochs, gradient norm clipped at 1, seed
20261031. Training uses only +, -, *, / and square root (its own `exp`, see
`src/math.rs`), so the same code and data give the same file on any machine.

**Leak, removed 2026-12-27.** Until then `train.tsv` held lines that differ from hand-written ones only in
case or punctuation ("launch steam?"): 79 of the 227 lines of `test.jsonl`, 28 of `test2`, 16 of `test3`,
14 of `test4`, 6 of `test5`, 11 of the 57 of `dev-hand`, 3 of the 120 of `novacore/eval/commands.jsonl`, 0 of
`test6`. The generator now compares tokens. Both files were made again and v6 was trained once more; that model
replaced the old one by a rule written before its scores were seen (`docs/logs/n4g-leak-retrain.log`).

    python3 intent/data/generate.py
    cargo run --release --manifest-path intent/Cargo.toml --bin intent-train -- \
        train --train intent/data/train.tsv --dev intent/data/dev.tsv --out intent/model/nova-intent.bin

### Retraining on the owner's own lessons (N4d)

With `[learning] enabled = true`, NovaCore keeps the owner's lessons
(`novacore/src/novacore/teaching.py`). On the owner's own computer only:

    PYTHONPATH=novacore/src python3 -m novacore --config novacore/config.toml --export-lessons mine.lessons.tsv
    cargo run --release --manifest-path intent/Cargo.toml --bin intent-train -- \
        train --train intent/data/train.tsv --dev intent/data/dev.tsv \
        --extra mine.lessons.tsv --extra-weight 20 --out mine.lessons.bin

Each lesson line is added `--extra-weight` times after the generated lines,
so the run is still deterministic. Both files hold the owner's commands:
`--export-lessons` writes only a name ending in `.lessons.tsv`, and with
`--extra` the trainer writes only a model named `*.lessons.bin`. `.gitignore`
lists both. The `--extra` input may have any name; keep it a `.lessons.tsv`.
Point `[router]` at `mine.lessons.bin` to use it. Such a
model is not one of the versions below and has no test set: how well it reads
new wording can only be measured on the owner's real commands.

## Decoding, fixed before training

The runtime takes the most probable intent. If it is an action and its
probability is below the threshold, the answer is chat. Slots: the first
B-x tag and the I-x tags that follow it (an I-x with no B-x before it also
starts a span). `apps.open` must name exactly one app the schema offers,
compared with spaces and punctuation removed and a trailing "app",
"application" or "program" ignored. `timer.set` needs a duration the runtime
can read (digits or number words, minutes or hours, "half an hour", "an
hour"), from 1 to 1440 minutes. `files.*` and `memory.save` need a non-empty
span. Anything that fails is chat.

v5 (N4f) decodes the tags as the most likely valid BIO sequence (Viterbi).
v6 (N4g) adds two rules, for the capabilities that read a slot (`apps.open`,
`files.*`, `timer.set`, `memory.save`, `music.play`, `docs.create`):

- **Slot rule.** Every token must be where the model itself gives at least
  even odds: P(O) >= 0.5 for a token the decoded path leaves outside the slots,
  P(B-x) + P(I-x) >= 0.5 for a token in slot x. Viterbi can only keep a path
  valid by overruling the model somewhere, and then the argument is cut or
  stretched. 0.5 is fixed by "even odds", not tuned.
- **Frame rule.** Every token left outside the slots must be a frame word: a
  word that `data/generate.py` puts outside the slots of action lines (its
  templates, prefixes, suffixes, places and clauses; `frame_words()`). The
  runtime holds the same list (`FRAME_WORDS`); `novacore/tests/test_intent.py`
  checks that the two agree. A token outside that list was never outside a slot
  in a training command, and in v6 development runs it was usually the cut end
  of a name. So a model retrained on the owner's lessons (N4d) reads a taught
  phrasing with a new frame word ("open spotify for my homework") as chat; the
  lesson itself still answers those exact words.

Both rules only turn actions into chat: a missed action is safe, a wrong one is not.

**The threshold is chosen on the development set only, by this rule written
before any training run:** the smallest value in 0.5, 0.6, 0.7, 0.8, 0.9 at
which the full runtime reads no chat line of `data/dev.tsv` as an action; 0.9
if none qualifies. The hand-written test set is scored once, after that choice, and never used
to change anything. Each version gets a new test set, committed before any of
its changes, because a scored set becomes development data:

| Version | Work order | Test set | Threshold chosen on |
|---|---|---|---|
| v1 | N4 | `data/test.jsonl` (gate not met) | `data/dev.tsv` (generated) |
| v2 | N4b | `data/test2.jsonl` (gate not met) | `data/dev.tsv` (generated) |
| v3 | N4c | `data/test3.jsonl` | `data/dev-hand.jsonl` (hand-written), smallest of 0.5 ... 0.95 with no chat line read as an action |
| v6 | N4g | `data/test6.jsonl` (gate not met: 85 right, 2 wrong, 2 false actions; the model without the leak, with the set already used: 81, 2, 2) | `data/test3.jsonl`, `test4.jsonl`, `test5.jsonl` and `dev-hand.jsonl`, same rule |

v3 also draws half of all slot values from random words (`data/words.txt`,
written once by `data/make_words.py` from Python's standard library sources)
and made-up words, so a span is learned by position, not by memory.
