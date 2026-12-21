use std::collections::hash_map::RandomState;
use std::collections::HashMap;
use std::time::Instant;

const N: usize = 800_000;

#[inline(always)]
fn splitmix64(mut x: u64) -> u64 {
    x = x.wrapping_add(0x9e3779b97f4a7c15);
    x = (x ^ (x >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
    x = (x ^ (x >> 27)).wrapping_mul(0x94d049bb133111eb);
    x ^ (x >> 31)
}

fn main() {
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
    let mut map: HashMap<u64, u64, RandomState> = HashMap::with_hasher(RandomState::new());
    let mut acc: u64 = 0;

    for i in 0..N {
        map.insert(keys[i], (i as u64) ^ 0xA5A5_5A5A);
    }
    for i in 0..(N * 2) {
        if let Some(v) = map.get(&lookup1[i]) {
            acc = acc.wrapping_add(*v);
        }
    }
    let mut i = 0usize;
    while i < N {
        if map.remove(&keys[i]).is_some() {
            acc = acc.wrapping_add(1);
        }
        i += 2;
    }
    for j in 0..(N / 2) {
        map.insert(reinsert_keys[j], (j as u64).wrapping_mul(31));
    }
    for j in 0..(N * 2) {
        if let Some(v) = map.get(&lookup2[j]) {
            acc = acc.wrapping_add(*v);
        }
    }
    let elapsed_ns = t0.elapsed().as_nanos() as u64;

    let total_ops = (N + 2 * N + N / 2 + N / 2 + 2 * N) as f64;
    let mops = total_ops * 1000.0 / (elapsed_ns as f64);

    println!("WORKLOAD=extra_hashmap_siphash");
    println!("TIME_NS={}", elapsed_ns);
    println!("THROUGHPUT={:.6}", mops);
    println!("THROUGHPUT_UNIT=Mops/s");
    println!("FINAL_LEN={}", map.len());
    println!("CHECKSUM={:016x}:{}", acc, map.len());
}
