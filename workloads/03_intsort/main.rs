use std::time::Instant;

const N: usize = 3_000_000;

fn splitmix64(state: &mut u64) -> u64 {
    *state = state.wrapping_add(0x9e3779b97f4a7c15);
    let mut z = *state;
    z = (z ^ (z >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94d049bb133111eb);
    z ^ (z >> 31)
}

fn insertion_sort(a: &mut [u64], lo: usize, hi: usize) {
    let mut i = lo + 1;
    while i < hi {
        let key = a[i];
        let mut j = i;
        while j > lo && a[j - 1] > key {
            a[j] = a[j - 1];
            j -= 1;
        }
        a[j] = key;
        i += 1;
    }
}

fn sift_down(a: &mut [u64], lo: usize, len: usize, mut root: usize) {
    loop {
        let left = 2 * root + 1;
        if left >= len {
            break;
        }
        let mut largest = left;
        let right = left + 1;
        if right < len && a[lo + right] > a[lo + left] {
            largest = right;
        }
        if a[lo + root] >= a[lo + largest] {
            break;
        }
        a.swap(lo + root, lo + largest);
        root = largest;
    }
}

fn heap_sort(a: &mut [u64], lo: usize, hi: usize) {
    let len = hi - lo;
    if len <= 1 {
        return;
    }
    let mut start = len / 2;
    while start > 0 {
        start -= 1;
        sift_down(a, lo, len, start);
    }
    let mut end = len;
    while end > 1 {
        end -= 1;
        a.swap(lo, lo + end);
        sift_down(a, lo, end, 0);
    }
}

fn median_of_three(a: &mut [u64], lo: usize, mid: usize, hi: usize) -> u64 {
    if a[mid] < a[lo] {
        a.swap(lo, mid);
    }
    if a[hi] < a[lo] {
        a.swap(lo, hi);
    }
    if a[hi] < a[mid] {
        a.swap(mid, hi);
    }
    a[mid]
}

fn introsort_impl(a: &mut [u64], mut lo: usize, mut hi: usize, mut depth_limit: u32) {
    while hi - lo > 16 {
        if depth_limit == 0 {
            heap_sort(a, lo, hi);
            return;
        }
        depth_limit -= 1;

        let mid = lo + (hi - lo) / 2;
        let pivot = median_of_three(a, lo, mid, hi - 1);

        // Hoare partition
        let mut i = lo;
        let mut j = hi - 1;
        loop {
            while a[i] < pivot {
                i += 1;
            }
            while a[j] > pivot {
                j -= 1;
            }
            if i >= j {
                break;
            }
            a.swap(i, j);
            i += 1;
            j -= 1;
        }
        let split = j + 1;

        // Recurse on smaller side, loop on larger side for O(log n) stack
        if split - lo < hi - split {
            introsort_impl(a, lo, split, depth_limit);
            lo = split;
        } else {
            introsort_impl(a, split, hi, depth_limit);
            hi = split;
        }
    }
    insertion_sort(a, lo, hi);
}

fn introsort(a: &mut [u64]) {
    let n = a.len();
    if n <= 1 {
        return;
    }
    let mut depth_limit = 0u32;
    let mut x = n;
    while x > 1 {
        x >>= 1;
        depth_limit += 1;
    }
    introsort_impl(a, 0, n, depth_limit * 2);
}

fn main() {
    let mut rng: u64 = 0xdead_beef_cafe_babe;
    let mut data = vec![0u64; N];

    let half = N / 2;
    let three_quarter = (N * 3) / 4;
    // 50% uniform pseudo-random
    for i in 0..half {
        data[i] = splitmix64(&mut rng);
    }
    // 25% nearly-sorted with local swaps
    for i in half..three_quarter {
        data[i] = (i as u64).wrapping_mul(17);
    }
    for _ in 0..(N / 40) {
        let i = half + (splitmix64(&mut rng) as usize % (three_quarter - half));
        let j = half + (splitmix64(&mut rng) as usize % (three_quarter - half));
        data.swap(i, j);
    }
    // 25% low-cardinality duplicates
    for i in three_quarter..N {
        data[i] = splitmix64(&mut rng) & 0xff;
    }

    let t0 = Instant::now();
    introsort(&mut data);
    let elapsed_ns = t0.elapsed().as_nanos() as u64;

    // Strict verification: sorted + exact FNV-1a checksum over all elements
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
    println!("WORKLOAD=03_intsort");
    println!("TIME_NS={}", elapsed_ns);
    println!("THROUGHPUT={:.6}", melem);
    println!("THROUGHPUT_UNIT=Melem/s");
    println!("SORTED_OK={}", if sorted_ok { 1 } else { 0 });
    println!("CHECKSUM={:016x}:{}", hash, if sorted_ok { 1 } else { 0 });
}
