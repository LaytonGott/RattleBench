use std::env;
use std::fs;
use std::time::Instant;

const WIDTH: usize = 1024;
const HEIGHT: usize = 1024;
const PASSES: usize = 6;

#[inline(always)]
fn splitmix64(state: &mut u64) -> u64 {
    *state = state.wrapping_add(0x9e3779b97f4a7c15);
    let mut z = *state;
    z = (z ^ (z >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94d049bb133111eb);
    z ^ (z >> 31)
}

fn generate_image() -> Vec<u8> {
    let mut img = vec![0u8; WIDTH * HEIGHT * 3];
    let mut rng: u64 = 0x2026_1219_abcd_0001;
    for y in 0..HEIGHT {
        for x in 0..WIDTH {
            let fx = (x as i64) - 512;
            let fy = (y as i64) - 512;
            let dist2 = fx * fx + fy * fy;
            // Base smooth sunset/ocean gradient
            let mut r = ((x * 200) / WIDTH) as i32 + ((y * 40) / HEIGHT) as i32;
            let mut g = ((y * 170) / HEIGHT) as i32 + 40;
            let mut b = 220 - ((x * 130) / WIDTH) as i32;

            // Concentric geometric rings
            if dist2 < 260 * 260 && dist2 > 210 * 210 {
                r = 245;
                g = 195;
                b = 70;
            } else if dist2 < 140 * 140 {
                r = 42;
                g = 160;
                b = 185;
            }
            // Diagonal crisp rectangle
            if x > 110 && x < 340 && y > 120 && y < 380 {
                r = 218;
                g = 78;
                b = 56;
            }
            // High-frequency checkerboard band at bottom
            if y > 760 && y < 920 && x > 120 && x < 904 {
                if ((x / 24) + (y / 24)) % 2 == 0 {
                    r = 235;
                    g = 232;
                    b = 226;
                } else {
                    r = 28;
                    g = 34;
                    b = 46;
                }
            }
            // Deterministic subtle sensor noise (-7..+7)
            let noise = ((splitmix64(&mut rng) & 15) as i32) - 7;
            let idx = (y * WIDTH + x) * 3;
            img[idx] = clamp_u8(r + noise);
            img[idx + 1] = clamp_u8(g + noise);
            img[idx + 2] = clamp_u8(b + noise);
        }
    }
    img
}

#[inline(always)]
fn clamp_u8(v: i32) -> u8 {
    if v < 0 {
        0
    } else if v > 255 {
        255
    } else {
        v as u8
    }
}

#[inline(always)]
fn clamp_coord(v: i32, max_v: i32) -> usize {
    if v < 0 {
        0
    } else if v >= max_v {
        (max_v - 1) as usize
    } else {
        v as usize
    }
}

#[inline(always)]
fn isqrt_u32(n: u32) -> u32 {
    if n == 0 {
        return 0;
    }
    let mut x = n;
    let mut y = (x + 1) / 2;
    while y < x {
        x = y;
        y = (x + n / x) / 2;
    }
    x
}

fn process_pipeline(src: &[u8], tmp: &mut [u8], blur: &mut [u8], luma: &mut [u8], dst: &mut [u8]) -> u64 {
    let w = WIDTH as i32;
    let h = HEIGHT as i32;

    // 1. Horizontal 5-tap Gaussian blur [1, 4, 6, 4, 1] / 16
    for y in 0..HEIGHT {
        let row = y * WIDTH;
        for x in 0..WIDTH {
            let xi = x as i32;
            let x0 = clamp_coord(xi - 2, w);
            let x1 = clamp_coord(xi - 1, w);
            let x2 = x;
            let x3 = clamp_coord(xi + 1, w);
            let x4 = clamp_coord(xi + 2, w);
            for ch in 0..3 {
                let s = (src[(row + x0) * 3 + ch] as u32)
                    + 4 * (src[(row + x1) * 3 + ch] as u32)
                    + 6 * (src[(row + x2) * 3 + ch] as u32)
                    + 4 * (src[(row + x3) * 3 + ch] as u32)
                    + (src[(row + x4) * 3 + ch] as u32);
                tmp[(row + x) * 3 + ch] = ((s + 8) >> 4) as u8;
            }
        }
    }

    // 2. Vertical 5-tap Gaussian blur [1, 4, 6, 4, 1] / 16
    for y in 0..HEIGHT {
        let yi = y as i32;
        let r0 = clamp_coord(yi - 2, h) * WIDTH;
        let r1 = clamp_coord(yi - 1, h) * WIDTH;
        let r2 = y * WIDTH;
        let r3 = clamp_coord(yi + 1, h) * WIDTH;
        let r4 = clamp_coord(yi + 2, h) * WIDTH;
        for x in 0..WIDTH {
            for ch in 0..3 {
                let s = (tmp[(r0 + x) * 3 + ch] as u32)
                    + 4 * (tmp[(r1 + x) * 3 + ch] as u32)
                    + 6 * (tmp[(r2 + x) * 3 + ch] as u32)
                    + 4 * (tmp[(r3 + x) * 3 + ch] as u32)
                    + (tmp[(r4 + x) * 3 + ch] as u32);
                blur[(r2 + x) * 3 + ch] = ((s + 8) >> 4) as u8;
            }
        }
    }

    // 3. Luminance extraction
    for i in 0..(WIDTH * HEIGHT) {
        let r = blur[i * 3] as u32;
        let g = blur[i * 3 + 1] as u32;
        let b = blur[i * 3 + 2] as u32;
        luma[i] = ((77 * r + 150 * g + 29 * b) >> 8) as u8;
    }

    // 4. 3x3 Sobel edge detection + edge-enhanced blend
    let mut edge_sum: u64 = 0;
    for y in 0..HEIGHT {
        let yi = y as i32;
        let ym = clamp_coord(yi - 1, h) * WIDTH;
        let yc = y * WIDTH;
        let yp = clamp_coord(yi + 1, h) * WIDTH;
        for x in 0..WIDTH {
            let xi = x as i32;
            let xm = clamp_coord(xi - 1, w);
            let xp = clamp_coord(xi + 1, w);

            let tl = luma[ym + xm] as i32;
            let tc = luma[ym + x] as i32;
            let tr = luma[ym + xp] as i32;
            let ml = luma[yc + xm] as i32;
            let mr = luma[yc + xp] as i32;
            let bl = luma[yp + xm] as i32;
            let bc = luma[yp + x] as i32;
            let br = luma[yp + xp] as i32;

            let gx = -tl + tr - 2 * ml + 2 * mr - bl + br;
            let gy = -tl - 2 * tc - tr + bl + 2 * bc + br;
            let mag_sq = (gx * gx + gy * gy) as u32;
            let mut mag = isqrt_u32(mag_sq) as i32;
            if mag > 255 {
                mag = 255;
            }
            edge_sum += mag as u64;

            let idx = (yc + x) * 3;
            let edge_boost = mag / 2;
            dst[idx] = clamp_u8((blur[idx] as i32) + edge_boost);
            dst[idx + 1] = clamp_u8((blur[idx + 1] as i32) + (edge_boost * 3) / 4);
            dst[idx + 2] = clamp_u8((blur[idx + 2] as i32) - edge_boost / 3);
        }
    }
    edge_sum
}

fn fnv1a_bytes(data: &[u8]) -> u64 {
    let mut h: u64 = 0xcbf29ce484222325;
    for i in 0..data.len() {
        h ^= data[i] as u64;
        h = h.wrapping_mul(0x100000001b3);
    }
    h
}

fn write_ppm(path: &str, pixels: &[u8]) {
    let header = format!("P6\n{} {}\n255\n", WIDTH, HEIGHT);
    let mut out = Vec::with_capacity(header.len() + pixels.len());
    out.extend_from_slice(header.as_bytes());
    out.extend_from_slice(pixels);
    fs::write(path, &out).expect("failed to write PPM");
}

fn main() {
    let args: Vec<String> = env::args().collect();
    let mut dump_in: Option<String> = None;
    let mut dump_out: Option<String> = None;
    let mut ai = 1usize;
    while ai + 1 < args.len() {
        if args[ai] == "--dump-in" {
            dump_in = Some(args[ai + 1].clone());
            ai += 2;
        } else if args[ai] == "--dump-out" {
            dump_out = Some(args[ai + 1].clone());
            ai += 2;
        } else {
            ai += 1;
        }
    }

    let img = generate_image();
    let mut src = img.clone();
    let mut tmp = vec![0u8; WIDTH * HEIGHT * 3];
    let mut blur = vec![0u8; WIDTH * HEIGHT * 3];
    let mut luma = vec![0u8; WIDTH * HEIGHT];
    let mut dst = vec![0u8; WIDTH * HEIGHT * 3];
    let mut total_edge_sum: u64 = 0;

    let t0 = Instant::now();
    for _ in 0..PASSES {
        total_edge_sum = total_edge_sum.wrapping_add(process_pipeline(&src, &mut tmp, &mut blur, &mut luma, &mut dst));
        // Swap dst -> src so each pass transforms the previous output
        std::mem::swap(&mut src, &mut dst);
    }
    let elapsed_ns = t0.elapsed().as_nanos() as u64;

    // Latest output is in `src` after the final swap
    let checksum = fnv1a_bytes(&src);
    if let Some(p) = dump_in {
        write_ppm(&p, &img);
    }
    if let Some(p) = dump_out {
        write_ppm(&p, &src);
    }

    let mpix_per_sec = ((WIDTH * HEIGHT * PASSES) as f64) * 1000.0 / (elapsed_ns as f64);
    println!("WORKLOAD=06_imageproc");
    println!("TIME_NS={}", elapsed_ns);
    println!("THROUGHPUT={:.6}", mpix_per_sec);
    println!("THROUGHPUT_UNIT=Mpix/s");
    println!("EDGE_SUM={}", total_edge_sum);
    println!("CHECKSUM={:016x}:{}", checksum, total_edge_sum);
}
