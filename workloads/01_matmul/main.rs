use std::time::Instant;

const N: usize = 896;

fn splitmix64(state: &mut u64) -> u64 {
    *state = state.wrapping_add(0x9e3779b97f4a7c15);
    let mut z = *state;
    z = (z ^ (z >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94d049bb133111eb);
    z ^ (z >> 31)
}

fn rand_f64(state: &mut u64) -> f64 {
    let r = (splitmix64(state) >> 11) as f64;
    (r * (1.0 / 9007199254740992.0)) * 2.0 - 1.0
}

fn matmul_ikj(a: &[f64], b: &[f64], c: &mut [f64], n: usize) {
    for i in 0..n {
        let row_i = i * n;
        for k in 0..n {
            let aik = a[row_i + k];
            let row_k = k * n;
            for j in 0..n {
                c[row_i + j] += aik * b[row_k + j];
            }
        }
    }
}

fn main() {
    let total = N * N;
    let mut rng: u64 = 0x1234_5678_9abc_def0;
    let mut a = vec![0.0f64; total];
    let mut b = vec![0.0f64; total];
    let mut c = vec![0.0f64; total];

    for i in 0..total {
        a[i] = rand_f64(&mut rng);
        b[i] = rand_f64(&mut rng);
    }

    let t0 = Instant::now();
    matmul_ikj(&a, &b, &mut c, N);
    let elapsed_ns = t0.elapsed().as_nanos() as u64;

    let mut trace = 0.0f64;
    let mut frob_sq = 0.0f64;
    for i in 0..N {
        trace += c[i * N + i];
    }
    for i in 0..total {
        let v = c[i];
        frob_sq += v * v;
    }

    let flops = 2.0 * (N as f64) * (N as f64) * (N as f64);
    let gflops = flops / (elapsed_ns as f64);

    println!("WORKLOAD=01_matmul");
    println!("TIME_NS={}", elapsed_ns);
    println!("THROUGHPUT={:.6}", gflops);
    println!("THROUGHPUT_UNIT=GFLOP/s");
    println!("TRACE={:.12}", trace);
    println!("FROB_SQ={:.12}", frob_sq);
    println!("CHECKSUM={:.6}:{:.6}", trace, frob_sq);
}
