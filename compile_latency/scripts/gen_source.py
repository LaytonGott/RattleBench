#!/usr/bin/env python3
"""
Deterministic matched Rust/Rattle source generator for compile-time benchmarks.

Uses only Python 3 stdlib and emits Rust 2024 source code accepted identically
by both `rustc`/`cargo` (1.100.1) and Rattle's Rust dialect (`rattle build --unproved`).

Every generated function executes and contributes to a single 64-bit hex checksum
printed on stdout, so no function is dead code. Runtime per binary stays under a
few milliseconds even at 50k lines so correctness gates are fast.

Supports:
  - --layout single : single `src/main.rs` crate (plus `Cargo.toml`)
  - --layout multi  : `src/main.rs`, `src/common.rs`, and `src/uXX.rs` modules

Supports deterministic edits for incremental/invalidation benchmarks:
  - body edit : changes one constant inside `unit_0` leaf function (`f_0_leaf`)
  - dep edit  : changes layout of widely used `State` struct (adds field `e: u64`
                and folds it into `State::mix`) so every dependent unit sees a
                changed type layout.
"""
import argparse
import json
import random
from pathlib import Path

MASK = (1 << 64) - 1


def u64(x: int) -> int:
    return x & MASK


def rotl(x: int, n: int) -> int:
    x &= MASK
    n &= 63
    return ((x << n) | (x >> (64 - n))) & MASK


def wadd(a: int, b: int) -> int:
    return (a + b) & MASK


def wmul(a: int, b: int) -> int:
    return (a * b) & MASK


def core_step_py(state_a: int, state_b: int, state_c: int, state_d: int, state_e: int, tag: int, x: int, dep_mode: bool):
    a = wadd(rotl(state_a ^ x, 7), 0x9E3779B97F4A7C15)
    b = wmul(state_b ^ a, 0xBF58476D1CE4E5B9)
    c = wadd(state_c, b ^ (tag & MASK))
    d = rotl(state_d ^ c, 19)
    if dep_mode:
        e = wadd(state_e ^ d, x | 1)
        a = a ^ rotl(e, 11)
        return a, b, c, d, e, (tag + 1) & 0xFFFFFFFF
    return a, b, c, d, state_e, (tag + 1) & 0xFFFFFFFF


def emit_common_rs(dep_mode: bool = False) -> str:
    if not dep_mode:
        return """// EDIT_DEP_STATE_BEGIN
pub struct State {
    pub a: u64,
    pub b: u64,
    pub c: u64,
    pub d: u64,
    pub tag: u32,
}

impl State {
    pub fn new(seed: u64) -> State {
        State {
            a: seed ^ 0x243F6A8885A308D3,
            b: seed.wrapping_add(0x13198A2E03707344),
            c: seed.rotate_left(17) ^ 0xA4093822299F31D0,
            d: seed.wrapping_mul(0x082EFA98EC4E6C89),
            tag: 1,
        }
    }

    pub fn mix(&mut self, x: u64) {
        self.a = (self.a ^ x).rotate_left(7).wrapping_add(0x9E3779B97F4A7C15);
        self.b = (self.b ^ self.a).wrapping_mul(0xBF58476D1CE4E5B9);
        self.c = self.c.wrapping_add(self.b ^ (self.tag as u64));
        self.d = (self.d ^ self.c).rotate_left(19);
        self.tag = self.tag.wrapping_add(1);
    }

    pub fn finalize(&self) -> u64 {
        self.a ^ self.b.rotate_left(13) ^ self.c.rotate_left(29) ^ self.d.rotate_left(43) ^ (self.tag as u64)
    }
}
// EDIT_DEP_STATE_END

pub trait Mixer {
    fn mix_val(&self, x: u64) -> u64;
    fn mix_twice(&self, x: u64) -> u64 {
        let y = self.mix_val(x);
        self.mix_val(y ^ 0x517CC1B727220A95)
    }
}

pub trait Reducer {
    type Out;
    fn reduce_pair(&self, a: u64, b: u64) -> Self::Out;
}

pub fn apply_generic<T: Mixer>(m: &T, st: &mut State, x: u64) -> u64 {
    let v = m.mix_twice(x);
    st.mix(v);
    v
}

pub fn combine_generic<A: Mixer, B: Reducer<Out = u64>>(a: &A, b: &B, x: u64, y: u64) -> u64 {
    let vx = a.mix_val(x);
    b.reduce_pair(vx, y)
}

pub enum Op {
    Add(u64),
    Mul(u64),
    Xor(u64),
    Rot(u32),
}

pub fn eval_op(x: u64, op: Op) -> u64 {
    match op {
        Op::Add(k) => x.wrapping_add(k),
        Op::Mul(k) => x.wrapping_mul(k),
        Op::Xor(k) => x ^ k,
        Op::Rot(r) => x.rotate_left(r),
    }
}

pub fn apply_closure<F: Fn(u64) -> u64>(f: F, x: u64) -> u64 {
    f(x)
}
"""
    else:
        return """// EDIT_DEP_STATE_BEGIN
pub struct State {
    pub a: u64,
    pub b: u64,
    pub c: u64,
    pub d: u64,
    pub e: u64,
    pub tag: u32,
}

impl State {
    pub fn new(seed: u64) -> State {
        State {
            a: seed ^ 0x243F6A8885A308D3,
            b: seed.wrapping_add(0x13198A2E03707344),
            c: seed.rotate_left(17) ^ 0xA4093822299F31D0,
            d: seed.wrapping_mul(0x082EFA98EC4E6C89),
            e: seed.rotate_left(31) ^ 0x452821E638D01377,
            tag: 1,
        }
    }

    pub fn mix(&mut self, x: u64) {
        self.a = (self.a ^ x).rotate_left(7).wrapping_add(0x9E3779B97F4A7C15);
        self.b = (self.b ^ self.a).wrapping_mul(0xBF58476D1CE4E5B9);
        self.c = self.c.wrapping_add(self.b ^ (self.tag as u64));
        self.d = (self.d ^ self.c).rotate_left(19);
        self.e = (self.e ^ self.d).wrapping_add(x | 1);
        self.a = self.a ^ self.e.rotate_left(11);
        self.tag = self.tag.wrapping_add(1);
    }

    pub fn finalize(&self) -> u64 {
        self.a ^ self.b.rotate_left(13) ^ self.c.rotate_left(29) ^ self.d.rotate_left(43) ^ self.e.rotate_left(5) ^ (self.tag as u64)
    }
}
// EDIT_DEP_STATE_END

pub trait Mixer {
    fn mix_val(&self, x: u64) -> u64;
    fn mix_twice(&self, x: u64) -> u64 {
        let y = self.mix_val(x);
        self.mix_val(y ^ 0x517CC1B727220A95)
    }
}

pub trait Reducer {
    type Out;
    fn reduce_pair(&self, a: u64, b: u64) -> Self::Out;
}

pub fn apply_generic<T: Mixer>(m: &T, st: &mut State, x: u64) -> u64 {
    let v = m.mix_twice(x);
    st.mix(v);
    v
}

pub fn combine_generic<A: Mixer, B: Reducer<Out = u64>>(a: &A, b: &B, x: u64, y: u64) -> u64 {
    let vx = a.mix_val(x);
    b.reduce_pair(vx, y)
}

pub enum Op {
    Add(u64),
    Mul(u64),
    Xor(u64),
    Rot(u32),
}

pub fn eval_op(x: u64, op: Op) -> u64 {
    match op {
        Op::Add(k) => x.wrapping_add(k),
        Op::Mul(k) => x.wrapping_mul(k),
        Op::Xor(k) => x ^ k,
        Op::Rot(r) => x.rotate_left(r),
    }
}

pub fn apply_closure<F: Fn(u64) -> u64>(f: F, x: u64) -> u64 {
    f(x)
}
"""


def make_unit_params(rng: random.Random, idx: int):
    return {
        "idx": idx,
        "k1": rng.getrandbits(64),
        "k2": rng.getrandbits(64) | 1,
        "k3": rng.getrandbits(64),
        "k4": rng.getrandbits(64) | 1,
        "r1": rng.randint(1, 31),
        "r2": rng.randint(1, 31),
        "op_kind": rng.randint(0, 3),
        "op_arg": rng.getrandbits(32) | 1,
        "loop_n": rng.randint(2, 4),
    }


def eval_unit_py(p: dict, st: list, body_edit: bool, dep_mode: bool) -> int:
    idx = p["idx"]
    k1 = p["k1"]
    k2 = p["k2"]
    k3 = p["k3"]
    k4 = p["k4"]
    r1 = p["r1"]
    r2 = p["r2"]
    op_kind = p["op_kind"]
    op_arg = p["op_arg"]
    loop_n = p["loop_n"]

    # leaf
    x = wadd(st[0], k1)
    if idx == 0 and body_edit:
        leaf = rotl(wmul(x ^ k3, wadd(k2, 0x12345)), r1)
    else:
        leaf = rotl(wmul(x ^ k3, k2), r1)

    # unit struct method
    acc = wadd(k1, leaf)
    acc = wmul(acc ^ k4, k2)
    acc = wadd(acc, rotl(k3, r2))

    # loop helper
    s = acc
    for i in range(loop_n):
        s = wadd(s, rotl(wmul(k1 ^ i, k4), (r1 + i) & 63))

    # while helper
    w = s
    j = 0
    while j < 2:
        w = wmul(wadd(w, k3), k2) ^ (j & MASK)
        j += 1

    # eval_op
    if op_kind == 0:
        ov = wadd(w, op_arg)
    elif op_kind == 1:
        ov = wmul(w, op_arg)
    elif op_kind == 2:
        ov = w ^ op_arg
    else:
        ov = rotl(w, op_arg % 64)

    # Mixer::mix_twice via apply_generic
    def mix_val(vx):
        return wadd(rotl(wmul(vx, k2) ^ k1, r1), k3)

    v1 = mix_val(ov)
    v2 = mix_val(v1 ^ 0x517CC1B727220A95)
    st[0], st[1], st[2], st[3], st[4], st[5] = core_step_py(st[0], st[1], st[2], st[3], st[4], st[5], v2, dep_mode)

    # combine_generic (Mixer + Reducer)
    vx = mix_val(v2)
    cv = wadd(rotl(vx ^ ov, r2), k4)

    # closure
    fv = wadd(cv ^ k1, rotl(cv, r1))

    # mix into state
    out = wadd(fv, v2)
    st[0], st[1], st[2], st[3], st[4], st[5] = core_step_py(st[0], st[1], st[2], st[3], st[4], st[5], out, dep_mode)
    return out


def emit_unit_rs(p: dict, use_common_prefix: bool = False) -> str:
    i = p["idx"]
    cp = "crate::common::" if use_common_prefix else ""
    op_expr = {
        0: f"{cp}Op::Add(0x{p['op_arg']:x}u64)",
        1: f"{cp}Op::Mul(0x{p['op_arg']:x}u64)",
        2: f"{cp}Op::Xor(0x{p['op_arg']:x}u64)",
        3: f"{cp}Op::Rot({p['op_arg'] % 64}u32)",
    }[p["op_kind"]]

    if i == 0:
        leaf_line = f"    // EDIT_BODY_MARKER\n    x.wrapping_mul(0x{p['k2']:x}u64).rotate_left({p['r1']}u32)"
    else:
        leaf_line = f"    x.wrapping_mul(0x{p['k2']:x}u64).rotate_left({p['r1']}u32)"

    return f"""
pub struct Unit{i} {{
    pub a: u64,
    pub b: u64,
}}

impl Unit{i} {{
    pub fn new(seed: u64) -> Unit{i} {{
        Unit{i} {{ a: 0x{p['k1']:x}u64.wrapping_add(seed), b: 0x{p['k3']:x}u64 }}
    }}

    pub fn step(&self, x: u64) -> u64 {{
        let y = (self.a ^ 0x{p['k4']:x}u64).wrapping_mul(0x{p['k2']:x}u64);
        y.wrapping_add(self.b.rotate_left({p['r2']}u32)) ^ x.wrapping_sub(x)
    }}
}}

impl {cp}Mixer for Unit{i} {{
    fn mix_val(&self, x: u64) -> u64 {{
        (x.wrapping_mul(0x{p['k2']:x}u64) ^ 0x{p['k1']:x}u64).rotate_left({p['r1']}u32).wrapping_add(0x{p['k3']:x}u64)
    }}
}}

impl {cp}Reducer for Unit{i} {{
    type Out = u64;
    fn reduce_pair(&self, a: u64, b: u64) -> u64 {{
        (a ^ b).rotate_left({p['r2']}u32).wrapping_add(0x{p['k4']:x}u64)
    }}
}}

pub fn f_{i}_leaf(seed: u64) -> u64 {{
    let x = seed.wrapping_add(0x{p['k1']:x}u64) ^ 0x{p['k3']:x}u64;
{leaf_line}
}}

pub fn f_{i}_loop(mut s: u64) -> u64 {{
    for idx in 0u64..{p['loop_n']}u64 {{
        let t = (0x{p['k1']:x}u64 ^ idx).wrapping_mul(0x{p['k4']:x}u64);
        s = s.wrapping_add(t.rotate_left(({p['r1']}u32).wrapping_add(idx as u32) & 63));
    }}
    let mut j = 0u64;
    while j < 2 {{
        s = s.wrapping_add(0x{p['k3']:x}u64).wrapping_mul(0x{p['k2']:x}u64) ^ j;
        j += 1;
    }}
    s
}}

pub fn run_unit_{i}(st: &mut {cp}State) -> u64 {{
    let leaf = f_{i}_leaf(st.a);
    let u = Unit{i}::new(leaf);
    let acc = u.step(0);
    let s = f_{i}_loop(acc);
    let ov = {cp}eval_op(s, {op_expr});
    let v2 = {cp}apply_generic(&u, st, ov);
    let cv = {cp}combine_generic(&u, &u, v2, ov);
    let fv = {cp}apply_closure(|z| z.wrapping_add(z.rotate_left({p['r1']}u32)) ^ 0x{p['k1']:x}u64, cv);
    let out = fv.wrapping_add(v2);
    st.mix(out);
    out
}}
"""


def fix_closure_py(p: dict, cv: int) -> int:
    # Matches: |z| z.wrapping_add(z.rotate_left(r1)) ^ k1
    # Note: in Rust `a.wrapping_add(b) ^ k1` has `+` tighter than `^`? No, method call binds tightest,
    # and method call result `^ k1`. So `(cv + rotl(cv, r1)) ^ k1`.
    return (wadd(cv, rotl(cv, p["r1"])) ^ p["k1"]) & MASK


def compute_checksum(params_list, body_edit: bool = False, dep_mode: bool = False) -> str:
    seed = 0x123456789ABCDEF0
    st = [
        seed ^ 0x243F6A8885A308D3,
        wadd(seed, 0x13198A2E03707344),
        rotl(seed, 17) ^ 0xA4093822299F31D0,
        wmul(seed, 0x082EFA98EC4E6C89),
        rotl(seed, 31) ^ 0x452821E638D01377,
        1,
    ]
    total = 0
    for p in params_list:
        idx = p["idx"]
        k1, k2, k3, k4 = p["k1"], p["k2"], p["k3"], p["k4"]
        r1, r2 = p["r1"], p["r2"]
        op_kind, op_arg, loop_n = p["op_kind"], p["op_arg"], p["loop_n"]

        x = wadd(st[0], k1) ^ k3
        if idx == 0 and body_edit:
            leaf = rotl(wmul(x, wadd(k2, 0x12345)), r1)
        else:
            leaf = rotl(wmul(x, k2), r1)

        ua = wadd(k1, leaf)
        ub = k3
        acc = wadd(wmul(ua ^ k4, k2), rotl(ub, r2))

        s = acc
        for ii in range(loop_n):
            t = wmul(k1 ^ ii, k4)
            s = wadd(s, rotl(t, (r1 + ii) & 63))
        j = 0
        while j < 2:
            s = wmul(wadd(s, k3), k2) ^ j
            j += 1

        if op_kind == 0:
            ov = wadd(s, op_arg)
        elif op_kind == 1:
            ov = wmul(s, op_arg)
        elif op_kind == 2:
            ov = s ^ op_arg
        else:
            ov = rotl(s, op_arg % 64)

        def mix_val(vx):
            return wadd(rotl(wmul(vx, k2) ^ k1, r1), k3)

        v2 = mix_val(mix_val(ov) ^ 0x517CC1B727220A95)
        st[0], st[1], st[2], st[3], st[4], st[5] = core_step_py(st[0], st[1], st[2], st[3], st[4], st[5], v2, dep_mode)

        vx = mix_val(v2)
        cv = wadd(rotl(vx ^ ov, r2), k4)
        fv = fix_closure_py(p, cv)
        out = wadd(fv, v2)
        st[0], st[1], st[2], st[3], st[4], st[5] = core_step_py(st[0], st[1], st[2], st[3], st[4], st[5], out, dep_mode)
        total = wadd(total, out)

    if dep_mode:
        fin = st[0] ^ rotl(st[1], 13) ^ rotl(st[2], 29) ^ rotl(st[3], 43) ^ rotl(st[4], 5) ^ (st[5] & MASK)
    else:
        fin = st[0] ^ rotl(st[1], 13) ^ rotl(st[2], 29) ^ rotl(st[3], 43) ^ (st[5] & MASK)
    return f"{(total ^ fin):016x}"


def apply_body_edit_text(text: str) -> str:
    marker = "// EDIT_BODY_MARKER\n    x.wrapping_mul(0x"
    pos = text.find(marker)
    if pos < 0:
        raise ValueError("EDIT_BODY_MARKER not found")
    start = pos + len(marker)
    end = text.index("u64)", start)
    old_hex = text[start:end]
    new_val = (int(old_hex, 16) + 0x12345) & MASK
    return text[:start] + f"{new_val:x}" + text[end:]


def apply_dep_edit_text(text: str) -> str:
    begin = "// EDIT_DEP_STATE_BEGIN\n"
    end_marker = "// EDIT_DEP_STATE_END"
    s = text.find(begin)
    e = text.find(end_marker)
    if s < 0 or e < 0:
        raise ValueError("EDIT_DEP_STATE markers not found")
    dep_common = emit_common_rs(dep_mode=True)
    db = dep_common.find(begin)
    de = dep_common.find(end_marker)
    return text[:s] + dep_common[db:de] + text[e:]


def generate(out_dir: Path, target_lines: int, seed: int, layout: str, crate_name: str, units_per_file: int = 8, force: bool = False):
    if out_dir.exists() and not out_dir.is_dir():
        raise ValueError(f"Output path exists and is not a directory: {out_dir}")
    if out_dir.exists() and any(out_dir.iterdir()) and not force:
        raise ValueError(
            f"Output directory already exists and is not empty: {out_dir}. "
            "Refusing to overwrite existing files (pass --force to overwrite)."
        )
    src_dir = out_dir / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)

    # Each unit is ~58 lines; common header is ~80 lines; main() is ~10 + N lines.
    lines_per_unit = 59
    overhead = 95
    n_units = max(4, round((target_lines - overhead) / lines_per_unit))

    params_list = [make_unit_params(rng, i) for i in range(n_units)]
    common_rs = emit_common_rs(dep_mode=False)

    files_written = []
    if layout == "single":
        parts = [common_rs]
        for p in params_list:
            parts.append(emit_unit_rs(p, use_common_prefix=False))
        calls = [f"    total = total.wrapping_add(run_unit_{i}(&mut st));" for i in range(n_units)]
        parts.append("\nfn main() {\n    let mut st = State::new(0x123456789ABCDEF0u64);\n    let mut total = 0u64;\n" + "\n".join(calls) + "\n    println!(\"{:016x}\", total ^ st.finalize());\n}\n")
        main_rs = src_dir / "main.rs"
        main_rs.write_text("".join(parts), encoding="utf-8")
        files_written.append(main_rs)
        body_edit_file = "src/main.rs"
        dep_edit_file = "src/main.rs"
    elif layout == "multi":
        (src_dir / "common.rs").write_text(common_rs, encoding="utf-8")
        files_written.append(src_dir / "common.rs")
        mod_decls = ["mod common;"]
        calls = []
        for start in range(0, n_units, units_per_file):
            chunk = params_list[start:start + units_per_file]
            mod_idx = start // units_per_file
            mod_name = f"u{mod_idx:03d}"
            mod_decls.append(f"mod {mod_name};")
            mod_text = "".join(emit_unit_rs(p, use_common_prefix=True) for p in chunk)
            mp = src_dir / f"{mod_name}.rs"
            mp.write_text(mod_text, encoding="utf-8")
            files_written.append(mp)
            for p in chunk:
                calls.append(f"    total = total.wrapping_add({mod_name}::run_unit_{p['idx']}(&mut st));")
        main_text = "\n".join(mod_decls) + "\n\nfn main() {\n    let mut st = common::State::new(0x123456789ABCDEF0u64);\n    let mut total = 0u64;\n" + "\n".join(calls) + "\n    println!(\"{:016x}\", total ^ st.finalize());\n}\n"
        main_rs = src_dir / "main.rs"
        main_rs.write_text(main_text, encoding="utf-8")
        files_written.append(main_rs)
        body_edit_file = "src/u000.rs"
        dep_edit_file = "src/common.rs"
    else:
        raise ValueError(f"Unknown layout: {layout}")

    cargo_toml = f"""[package]
name = "{crate_name}"
version = "0.1.0"
edition = "2024"

[[bin]]
name = "{crate_name}"
path = "src/main.rs"
"""
    (out_dir / "Cargo.toml").write_text(cargo_toml, encoding="utf-8")

    actual_lines = sum(len(f.read_text(encoding="utf-8").splitlines()) for f in files_written)
    meta = {
        "crate_name": crate_name,
        "layout": layout,
        "seed": seed,
        "target_lines": target_lines,
        "actual_lines": actual_lines,
        "n_units": n_units,
        "n_files": len(files_written),
        "body_edit_file": body_edit_file,
        "dep_edit_file": dep_edit_file,
        "checksum_base": compute_checksum(params_list, body_edit=False, dep_mode=False),
        "checksum_body_edit": compute_checksum(params_list, body_edit=True, dep_mode=False),
        "checksum_dep_edit": compute_checksum(params_list, body_edit=False, dep_mode=True),
    }
    (out_dir / "meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return meta


def main():
    ap = argparse.ArgumentParser(description="Generate matched Rust/Rattle benchmark crate")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--lines", type=int, default=1000)
    ap.add_argument("--seed", type=int, default=20261220)
    ap.add_argument("--layout", choices=["single", "multi"], default="single")
    ap.add_argument("--crate-name", type=str, default="rb_bench")
    ap.add_argument("--units-per-file", type=int, default=8)
    ap.add_argument("--force", action="store_true", help="Allow writing into a non-empty --out directory")
    args = ap.parse_args()
    meta = generate(args.out, args.lines, args.seed, args.layout, args.crate_name, args.units_per_file, force=args.force)
    print(json.dumps(meta, indent=2))


if __name__ == "__main__":
    main()
