#!/usr/bin/env python3
"""Writes a very small language model with RANDOM weights, to test a model
runner without a download (K6-15). It knows nothing: what it writes is noise,
but the same noise wherever the arithmetic is the same.

usage: gen-tiny-gguf.py OUT.gguf

Layout: the GGUF specification, version 3 (docs/gguf.md in the ggml
repository). The architecture is "llama"; the vocabulary has the 256 byte
tokens, printable ASCII, and some words. The big matrices are Q4_0, four bits a
weight, as in the models people really run. Only random.random() is used, which
Python keeps the same between versions for the same seed.
"""
import random
import struct
import sys

EMBED, LAYERS, HEADS, FEED, CONTEXT = 64, 2, 4, 128, 8192
ALIGN = 32
U32, I32, F32, STR, ARR = 4, 5, 6, 8, 9          # GGUF value types
T_F32, T_Q4_0 = 0, 2                             # ggml tensor types
NORMAL, UNKNOWN, CONTROL, BYTE = 1, 2, 3, 6      # token types
# Found by trying: with this seed NovaCore's router picks an action for the words
# in kernel/user/llama-probe/brain.py; with most seeds it picks chat.
SEED = 20261309
# Words that are common in NovaCore's prompts, so that those are fewer tokens.
WORDS = """the of to and a in is it you that open close timer minutes play music what time file note with are one name
action actions words arguments application object owner text router folders files value answer list volume notes chat
from its that this computer your for not or anything else exactly route capability query none example examples media
screen date current document title contains folder size level reminder some after found only choose never run
""".split()


def text(s):
    b = s.encode()
    return struct.pack("<Q", len(b)) + b


def value(kind, v):
    if kind == ARR:
        inner, items = v
        return struct.pack("<IQ", inner, len(items)) + b"".join(value(inner, i) for i in items)
    return text(v) if kind == STR else struct.pack({U32: "<I", I32: "<i", F32: "<f"}[kind], v)


def vocabulary():
    rows = [("<unk>", 0.0, UNKNOWN), ("<s>", 0.0, CONTROL), ("</s>", 0.0, CONTROL)]
    rows += [(f"<0x{b:02X}>", 0.0, BYTE) for b in range(256)]
    # The tokenizer joins two tokens at a time, so a word needs all its beginnings.
    starts = dict.fromkeys("\u2581" + w[:n] for w in WORDS for n in range(1, len(w) + 1))
    rows += [(s, -float(n), NORMAL) for n, s in enumerate(starts)]
    singles = ["\u2581"] + [chr(c) for c in range(33, 127)]
    return rows + [(c, -1000.0 - n, NORMAL) for n, c in enumerate(singles)]


def tensors(vocab):
    square, wide = (EMBED, EMBED), (EMBED, FEED)
    yield "token_embd.weight", (EMBED, vocab), T_F32
    for n in range(LAYERS):
        yield f"blk.{n}.attn_norm.weight", (EMBED,), T_F32
        for part in ("attn_q", "attn_k", "attn_v", "attn_output"):
            yield f"blk.{n}.{part}.weight", square, T_Q4_0
        yield f"blk.{n}.ffn_norm.weight", (EMBED,), T_F32
        yield f"blk.{n}.ffn_gate.weight", wide, T_Q4_0
        yield f"blk.{n}.ffn_down.weight", (FEED, EMBED), T_Q4_0
        yield f"blk.{n}.ffn_up.weight", wide, T_Q4_0
    yield "output_norm.weight", (EMBED,), T_F32
    yield "output.weight", (EMBED, vocab), T_F32


def weights(rng, name, shape, kind):
    count = 1
    for d in shape:
        count *= d
    if name.endswith("norm.weight"):
        return struct.pack(f"<{count}f", *[1.0] * count)
    if kind == T_F32:
        return struct.pack(f"<{count}f", *[rng.random() - 0.5 for _ in range(count)])
    # Q4_0: for 32 weights a half-precision scale and 32 numbers from -8 to 7.
    return b"".join(struct.pack("<e", 0.02 + 0.01 * rng.random()) + bytes(int(rng.random() * 256) for _ in range(16))
                    for _ in range(count // 32))


def model(seed=SEED):
    vocab = vocabulary()
    rng = random.Random(seed)
    meta = [
        ("general.architecture", STR, "llama"), ("general.name", STR, "NOVA test model, random weights"),
        ("llama.context_length", U32, CONTEXT), ("llama.embedding_length", U32, EMBED),
        ("llama.block_count", U32, LAYERS), ("llama.feed_forward_length", U32, FEED),
        ("llama.attention.head_count", U32, HEADS), ("llama.attention.head_count_kv", U32, HEADS),
        ("llama.attention.layer_norm_rms_epsilon", F32, 1e-5), ("llama.rope.dimension_count", U32, EMBED // HEADS),
        ("llama.vocab_size", U32, len(vocab)), ("tokenizer.ggml.model", STR, "llama"),
        ("tokenizer.ggml.tokens", ARR, (STR, [v[0] for v in vocab])),
        ("tokenizer.ggml.scores", ARR, (F32, [v[1] for v in vocab])),
        ("tokenizer.ggml.token_type", ARR, (I32, [v[2] for v in vocab])),
        ("tokenizer.ggml.unknown_token_id", U32, 0), ("tokenizer.ggml.bos_token_id", U32, 1),
        ("tokenizer.ggml.eos_token_id", U32, 2),
    ]
    head, data, listed = b"", b"", list(tensors(len(vocab)))
    for name, shape, kind in listed:
        head += text(name) + struct.pack(f"<I{len(shape)}QIQ", len(shape), *shape, kind, len(data))
        data += weights(rng, name, shape, kind)
        data += b"\0" * (-len(data) % ALIGN)
    out = b"GGUF" + struct.pack("<IQQ", 3, len(listed), len(meta))
    out += b"".join(text(k) + struct.pack("<I", t) + value(t, v) for k, t, v in meta) + head
    return out + b"\0" * (-len(out) % ALIGN) + data


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: gen-tiny-gguf.py OUT.gguf")
    blob = model()
    with open(sys.argv[1], "wb") as f:
        f.write(blob)
    print(f"{sys.argv[1]}: {len(blob)} bytes, random weights")
