use std::time::Instant;

const N: usize = 3_000_000;

fn splitmix64(state: &mut u64) -> u64 {
    *state = state.wrapping_add(0x9e3779b97f4a7c15);
    let mut z = *state;
    z = (z ^ (z >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94d049bb133111eb);
    z ^ (z >> 31)
}

fn main() {
    let mut rng: u64 = 0xdead_beef_cafe_babe;
    let mut data = vec![0u64; N];

    let half = N / 2;
    let three_quarter = (N * 3) / 4;
    for i in 0..half {
        data[i] = splitmix64(&mut rng);
    }
    for i in half..three_quarter {
        data[i] = (i as u64).wrapping_mul(17);
    }
    for _ in 0..(N / 40) {
        let i = half + (splitmix64(&mut rng) as usize % (three_quarter - half));
        let j = half + (splitmix64(&mut rng) as usize % (three_quarter - half));
        data.swap(i, j);
    }
    for i in three_quarter..N {
        data[i] = splitmix64(&mut rng) & 0xff;
    }

    let t0 = Instant::now();
    data.sort_unstable();
    let elapsed_ns = t0.elapsed().as_nanos() as u64;

    let mut sorted_ok = true;
    let mut hash: u64 = 0xcbf29ce484222325;
    for i in 0..N {
        if i > 0 && data[i] < data[i - 1] {
            sorted_ok = false;
        }
        hash ^= data[i];
        hash = hash.wrapping_mul(0x100000001b3);
    }

    let melem = (N as f64) * 1000.0 / (elapsed_ns as f64);
    println!("WORKLOAD=extra_sort_stdlib");
    println!("TIME_NS={}", elapsed_ns);
    println!("THROUGHPUT={:.6}", melem);
    println!("THROUGHPUT_UNIT=Melem/s");
    println!("SORTED_OK={}", if sorted_ok { 1 } else { 0 });
    println!("CHECKSUM={:016x}:{}", hash, if sorted_ok { 1 } else { 0 });
}
