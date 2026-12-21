use std::time::Instant;

const CORPUS_TARGET_BYTES: usize = 36 * 1024 * 1024;
const VOCAB_SIZE: usize = 4096;

#[inline(always)]
fn splitmix64(state: &mut u64) -> u64 {
    *state = state.wrapping_add(0x9e3779b97f4a7c15);
    let mut z = *state;
    z = (z ^ (z >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94d049bb133111eb);
    z ^ (z >> 31)
}

fn generate_corpus() -> Vec<u8> {
    // Deterministic 4096-word vocabulary with realistic length distribution
    let mut rng: u64 = 0x517c_c1b7_2722_0a95;
    let alphabet = b"abcdefghijklmnopqrstuvwxyz";
    let mut vocab: Vec<Vec<u8>> = Vec::with_capacity(VOCAB_SIZE);
    for i in 0..VOCAB_SIZE {
        let len = 3 + ((splitmix64(&mut rng) as usize) % 9);
        let mut w = Vec::with_capacity(len);
        let capitalize = (i % 7) == 0;
        for j in 0..len {
            let ch = alphabet[(splitmix64(&mut rng) as usize) % 26];
            if capitalize && j == 0 {
                w.push(ch - 32);
            } else {
                w.push(ch);
            }
        }
        vocab.push(w);
    }

    // Build ~24 MiB synthetic log/prose corpus with Zipf-like skew (squared uniform)
    let mut corpus = Vec::with_capacity(CORPUS_TARGET_BYTES + 64);
    let mut word_in_line = 0usize;
    let mut line_no = 1u64;
    while corpus.len() < CORPUS_TARGET_BYTES {
        if word_in_line == 0 {
            corpus.extend_from_slice(b"[2026-12-19] info seq=");
            // Fast fixed-digit decimal tag
            let mut tmp = line_no;
            let mut buf = [0u8; 8];
            let mut p = 8usize;
            while p > 0 {
                p -= 1;
                buf[p] = b'0' + ((tmp % 10) as u8);
                tmp /= 10;
            }
            corpus.extend_from_slice(&buf);
            corpus.extend_from_slice(b": ");
            line_no += 1;
        }
        // Skewed index so frequent words repeat realistically
        let r = splitmix64(&mut rng);
        let u = (r as f64) / (u64::MAX as f64);
        let idx = ((u * u * u) * (VOCAB_SIZE as f64)) as usize;
        let wi = if idx < VOCAB_SIZE { idx } else { VOCAB_SIZE - 1 };
        corpus.extend_from_slice(&vocab[wi]);
        word_in_line += 1;

        let sep = splitmix64(&mut rng) & 31;
        if word_in_line >= 12 {
            corpus.push(b'.');
            corpus.push(b'\n');
            word_in_line = 0;
        } else if sep == 0 {
            corpus.extend_from_slice(b", ");
        } else if sep == 1 {
            corpus.extend_from_slice(b"; ");
        } else if sep == 2 {
            corpus.extend_from_slice(b" - ");
        } else {
            corpus.push(b' ');
        }
    }
    corpus
}

#[derive(Clone, Copy)]
struct Entry {
    hash: u64,
    offset: u32,
    len: u32,
    count: u64,
}

#[inline(always)]
fn ascii_lower(b: u8) -> u8 {
    if b >= b'A' && b <= b'Z' {
        b | 32
    } else {
        b
    }
}

#[inline(always)]
fn is_ascii_alpha(b: u8) -> bool {
    (b >= b'a' && b <= b'z') || (b >= b'A' && b <= b'Z')
}

#[inline]
fn eq_ignore_ascii_case(data: &[u8], off1: usize, off2: usize, len: usize) -> bool {
    for k in 0..len {
        if ascii_lower(data[off1 + k]) != ascii_lower(data[off2 + k]) {
            return false;
        }
    }
    true
}

fn lex_cmp_ignore_case(data: &[u8], e1: Entry, e2: Entry) -> i32 {
    let min_len = if e1.len < e2.len { e1.len } else { e2.len } as usize;
    let o1 = e1.offset as usize;
    let o2 = e2.offset as usize;
    for k in 0..min_len {
        let a = ascii_lower(data[o1 + k]);
        let b = ascii_lower(data[o2 + k]);
        if a < b {
            return -1;
        }
        if a > b {
            return 1;
        }
    }
    if e1.len < e2.len {
        -1
    } else if e1.len > e2.len {
        1
    } else {
        0
    }
}

struct WordTable {
    entries: Vec<Entry>,
    len: usize,
    mask: usize,
}

impl WordTable {
    fn new(cap: usize) -> Self {
        let mut c = 1024usize;
        while c < cap {
            c <<= 1;
        }
        WordTable {
            entries: vec![
                Entry {
                    hash: 0,
                    offset: 0,
                    len: 0,
                    count: 0,
                };
                c
            ],
            len: 0,
            mask: c - 1,
        }
    }

    fn grow(&mut self) {
        let new_cap = self.entries.len() * 2;
        let new_mask = new_cap - 1;
        let mut new_entries = vec![
            Entry {
                hash: 0,
                offset: 0,
                len: 0,
                count: 0,
            };
            new_cap
        ];
        for i in 0..self.entries.len() {
            let e = self.entries[i];
            if e.count != 0 {
                let mut idx = (e.hash as usize) & new_mask;
                while new_entries[idx].count != 0 {
                    idx = (idx + 1) & new_mask;
                }
                new_entries[idx] = e;
            }
        }
        self.entries = new_entries;
        self.mask = new_mask;
    }

    #[inline]
    fn bump(&mut self, data: &[u8], hash: u64, offset: usize, wlen: usize) {
        if (self.len + 1) * 10 > self.entries.len() * 7 {
            self.grow();
        }
        let mut idx = (hash as usize) & self.mask;
        loop {
            let cur = self.entries[idx];
            if cur.count == 0 {
                self.entries[idx] = Entry {
                    hash,
                    offset: offset as u32,
                    len: wlen as u32,
                    count: 1,
                };
                self.len += 1;
                return;
            }
            if cur.hash == hash
                && (cur.len as usize) == wlen
                && eq_ignore_ascii_case(data, cur.offset as usize, offset, wlen)
            {
                self.entries[idx].count = cur.count + 1;
                return;
            }
            idx = (idx + 1) & self.mask;
        }
    }
}

fn process_corpus(data: &[u8]) -> (u64, usize, u64) {
    let mut table = WordTable::new(8192);
    let mut total_tokens: u64 = 0;
    let n = data.len();
    let mut i = 0usize;

    while i < n {
        while i < n && !is_ascii_alpha(data[i]) {
            i += 1;
        }
        if i >= n {
            break;
        }
        let start = i;
        let mut h: u64 = 0xcbf29ce484222325;
        while i < n && is_ascii_alpha(data[i]) {
            h ^= ascii_lower(data[i]) as u64;
            h = h.wrapping_mul(0x100000001b3);
            i += 1;
        }
        table.bump(data, h, start, i - start);
        total_tokens += 1;
    }

    // Track top 10 entries by (count desc, lex asc)
    let mut top = [Entry {
        hash: 0,
        offset: 0,
        len: 0,
        count: 0,
    }; 10];
    let mut top_len = 0usize;

    for idx in 0..table.entries.len() {
        let e = table.entries[idx];
        if e.count == 0 {
            continue;
        }
        // Check if e beats the last slot
        if top_len == 10 {
            let last = top[9];
            if e.count < last.count
                || (e.count == last.count && lex_cmp_ignore_case(data, e, last) >= 0)
            {
                continue;
            }
        }
        let mut pos = if top_len < 10 {
            top_len += 1;
            top_len - 1
        } else {
            9
        };
        top[pos] = e;
        while pos > 0 {
            let prev = top[pos - 1];
            let better = top[pos].count > prev.count
                || (top[pos].count == prev.count
                    && lex_cmp_ignore_case(data, top[pos], prev) < 0);
            if better {
                top[pos - 1] = top[pos];
                top[pos] = prev;
                pos -= 1;
            } else {
                break;
            }
        }
    }

    let mut check: u64 = 0xcbf29ce484222325;
    check ^= total_tokens;
    check = check.wrapping_mul(0x100000001b3);
    check ^= table.len as u64;
    check = check.wrapping_mul(0x100000001b3);
    for k in 0..top_len {
        check ^= top[k].hash;
        check = check.wrapping_mul(0x100000001b3);
        check ^= top[k].count;
        check = check.wrapping_mul(0x100000001b3);
    }

    (total_tokens, table.len, check)
}

fn main() {
    let corpus = generate_corpus();

    let t0 = Instant::now();
    let (total_tokens, unique_words, checksum) = process_corpus(&corpus);
    let elapsed_ns = t0.elapsed().as_nanos() as u64;

    let mb_per_sec = (corpus.len() as f64) * 1000.0 / (elapsed_ns as f64);
    println!("WORKLOAD=05_textproc");
    println!("TIME_NS={}", elapsed_ns);
    println!("THROUGHPUT={:.6}", mb_per_sec);
    println!("THROUGHPUT_UNIT=MB/s");
    println!("CORPUS_BYTES={}", corpus.len());
    println!("TOTAL_TOKENS={}", total_tokens);
    println!("UNIQUE_WORDS={}", unique_words);
    println!("CHECKSUM={:016x}:{}:{}", checksum, total_tokens, unique_words);
}
