use std::time::Instant;

const N: usize = 800_000;
const EMPTY_KEY: u64 = u64::MAX;

#[inline(always)]
fn splitmix64(mut x: u64) -> u64 {
    x = x.wrapping_add(0x9e3779b97f4a7c15);
    x = (x ^ (x >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
    x = (x ^ (x >> 27)).wrapping_mul(0x94d049bb133111eb);
    x ^ (x >> 31)
}

#[inline(always)]
fn hash_key(k: u64) -> u64 {
    let mut z = k.wrapping_mul(0x9e3779b97f4a7c15);
    z = (z ^ (z >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
    z ^ (z >> 27)
}

struct HashMapU64 {
    keys: Vec<u64>,
    vals: Vec<u64>,
    len: usize,
    mask: usize,
}

impl HashMapU64 {
    fn new(cap: usize) -> Self {
        let mut c = 16usize;
        while c < cap {
            c <<= 1;
        }
        HashMapU64 {
            keys: vec![EMPTY_KEY; c],
            vals: vec![0; c],
            len: 0,
            mask: c - 1,
        }
    }

    fn grow(&mut self) {
        let new_cap = self.keys.len() * 2;
        let new_mask = new_cap - 1;
        let mut new_keys = vec![EMPTY_KEY; new_cap];
        let mut new_vals = vec![0u64; new_cap];
        for i in 0..self.keys.len() {
            let k = self.keys[i];
            if k != EMPTY_KEY {
                let mut idx = (hash_key(k) as usize) & new_mask;
                while new_keys[idx] != EMPTY_KEY {
                    idx = (idx + 1) & new_mask;
                }
                new_keys[idx] = k;
                new_vals[idx] = self.vals[i];
            }
        }
        self.keys = new_keys;
        self.vals = new_vals;
        self.mask = new_mask;
    }

    #[inline]
    fn insert(&mut self, key: u64, val: u64) {
        if (self.len + 1) * 10 > self.keys.len() * 7 {
            self.grow();
        }
        let mut idx = (hash_key(key) as usize) & self.mask;
        loop {
            let cur = self.keys[idx];
            if cur == EMPTY_KEY {
                self.keys[idx] = key;
                self.vals[idx] = val;
                self.len += 1;
                return;
            }
            if cur == key {
                self.vals[idx] = val;
                return;
            }
            idx = (idx + 1) & self.mask;
        }
    }

    #[inline]
    fn get(&self, key: u64) -> Option<u64> {
        let mut idx = (hash_key(key) as usize) & self.mask;
        loop {
            let cur = self.keys[idx];
            if cur == key {
                return Some(self.vals[idx]);
            }
            if cur == EMPTY_KEY {
                return None;
            }
            idx = (idx + 1) & self.mask;
        }
    }

    #[inline]
    fn remove(&mut self, key: u64) -> bool {
        let mut idx = (hash_key(key) as usize) & self.mask;
        loop {
            let cur = self.keys[idx];
            if cur == EMPTY_KEY {
                return false;
            }
            if cur == key {
                break;
            }
            idx = (idx + 1) & self.mask;
        }
        // Tombstone-free backward shift deletion
        let mut empty = idx;
        let mut scan = (idx + 1) & self.mask;
        loop {
            let k = self.keys[scan];
            if k == EMPTY_KEY {
                break;
            }
            let home = (hash_key(k) as usize) & self.mask;
            let dist_scan = scan.wrapping_sub(home) & self.mask;
            let dist_empty = empty.wrapping_sub(home) & self.mask;
            if dist_empty < dist_scan {
                self.keys[empty] = k;
                self.vals[empty] = self.vals[scan];
                empty = scan;
            }
            scan = (scan + 1) & self.mask;
        }
        self.keys[empty] = EMPTY_KEY;
        self.len -= 1;
        true
    }
}

fn main() {
    // Pre-generate deterministic key workloads outside timing
    let mut keys = Vec::with_capacity(N);
    let mut reinsert_keys = Vec::with_capacity(N / 2);
    let mut lookup1 = Vec::with_capacity(N * 2);
    let mut lookup2 = Vec::with_capacity(N * 2);

    for i in 0..N {
        keys.push(splitmix64(i as u64) & 0xFFFF_FFFF_FFFF_FFFE);
    }
    for i in 0..(N / 2) {
        reinsert_keys.push(splitmix64((N + i) as u64) & 0xFFFF_FFFF_FFFF_FFFE);
    }
    for i in 0..(N * 2) {
        let r = splitmix64((2 * N + i) as u64);
        if (i & 1) == 0 {
            lookup1.push(keys[(r as usize) % N]);
        } else {
            lookup1.push(r & 0xFFFF_FFFF_FFFF_FFFE);
        }
    }
    for i in 0..(N * 2) {
        let r = splitmix64((5 * N + i) as u64);
        if (i & 1) == 0 {
            lookup2.push(keys[(r as usize) % N]);
        } else {
            lookup2.push(reinsert_keys[(r as usize) % (N / 2)]);
        }
    }

    let t0 = Instant::now();
    let mut map = HashMapU64::new(16);
    let mut acc: u64 = 0;

    for i in 0..N {
        map.insert(keys[i], (i as u64) ^ 0xA5A5_5A5A);
    }
    for i in 0..(N * 2) {
        if let Some(v) = map.get(lookup1[i]) {
            acc = acc.wrapping_add(v);
        }
    }
    let mut i = 0usize;
    while i < N {
        if map.remove(keys[i]) {
            acc = acc.wrapping_add(1);
        }
        i += 2;
    }
    for j in 0..(N / 2) {
        map.insert(reinsert_keys[j], (j as u64).wrapping_mul(31));
    }
    for j in 0..(N * 2) {
        if let Some(v) = map.get(lookup2[j]) {
            acc = acc.wrapping_add(v);
        }
    }
    let elapsed_ns = t0.elapsed().as_nanos() as u64;

    let total_ops = (N + 2 * N + N / 2 + N / 2 + 2 * N) as f64;
    let mops = total_ops * 1000.0 / (elapsed_ns as f64);

    println!("WORKLOAD=04_hashmap");
    println!("TIME_NS={}", elapsed_ns);
    println!("THROUGHPUT={:.6}", mops);
    println!("THROUGHPUT_UNIT=Mops/s");
    println!("FINAL_LEN={}", map.len);
    println!("CHECKSUM={:016x}:{}", acc, map.len);
}
