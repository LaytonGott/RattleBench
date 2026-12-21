use std::env;
use std::fs;
use std::time::Instant;

const WIDTH: usize = 640;
const HEIGHT: usize = 360;
const MAX_DEPTH: i32 = 4;
const SAMPLES: usize = 2; // 2x2 supersampling

#[derive(Clone, Copy)]
struct Vec3 {
    x: f64,
    y: f64,
    z: f64,
}

impl Vec3 {
    fn new(x: f64, y: f64, z: f64) -> Self {
        Vec3 { x, y, z }
    }
    fn add(self, o: Vec3) -> Vec3 {
        Vec3::new(self.x + o.x, self.y + o.y, self.z + o.z)
    }
    fn sub(self, o: Vec3) -> Vec3 {
        Vec3::new(self.x - o.x, self.y - o.y, self.z - o.z)
    }
    fn mul(self, s: f64) -> Vec3 {
        Vec3::new(self.x * s, self.y * s, self.z * s)
    }
    fn mul_vec(self, o: Vec3) -> Vec3 {
        Vec3::new(self.x * o.x, self.y * o.y, self.z * o.z)
    }
    fn dot(self, o: Vec3) -> f64 {
        self.x * o.x + self.y * o.y + self.z * o.z
    }
    fn cross(self, o: Vec3) -> Vec3 {
        Vec3::new(
            self.y * o.z - self.z * o.y,
            self.z * o.x - self.x * o.z,
            self.x * o.y - self.y * o.x,
        )
    }
    fn len(self) -> f64 {
        self.dot(self).sqrt()
    }
    fn normalize(self) -> Vec3 {
        let l = self.len();
        if l > 0.0 {
            self.mul(1.0 / l)
        } else {
            self
        }
    }
    fn reflect(self, n: Vec3) -> Vec3 {
        self.sub(n.mul(2.0 * self.dot(n)))
    }
}

#[derive(Clone, Copy)]
struct Sphere {
    center: Vec3,
    radius: f64,
    albedo: Vec3,
    reflectivity: f64,
    specular_pow: f64,
    specular_str: f64,
}

#[derive(Clone, Copy)]
struct Hit {
    t: f64,
    point: Vec3,
    normal: Vec3,
    albedo: Vec3,
    reflectivity: f64,
    specular_pow: f64,
    specular_str: f64,
}

#[derive(Clone, Copy)]
struct Light {
    pos: Vec3,
    color: Vec3,
}

fn build_scene() -> Vec<Sphere> {
    vec![
        // Center hero mirror sphere
        Sphere {
            center: Vec3::new(0.0, 1.15, -4.5),
            radius: 1.15,
            albedo: Vec3::new(0.92, 0.95, 1.0),
            reflectivity: 0.78,
            specular_pow: 180.0,
            specular_str: 0.9,
        },
        // Left terracotta glossy sphere
        Sphere {
            center: Vec3::new(-2.15, 0.85, -3.7),
            radius: 0.85,
            albedo: Vec3::new(0.86, 0.36, 0.24),
            reflectivity: 0.20,
            specular_pow: 48.0,
            specular_str: 0.45,
        },
        // Right teal reflective sphere
        Sphere {
            center: Vec3::new(2.05, 0.95, -4.0),
            radius: 0.95,
            albedo: Vec3::new(0.16, 0.62, 0.64),
            reflectivity: 0.42,
            specular_pow: 96.0,
            specular_str: 0.65,
        },
        // Foreground golden sphere
        Sphere {
            center: Vec3::new(-0.95, 0.42, -2.35),
            radius: 0.42,
            albedo: Vec3::new(0.94, 0.68, 0.22),
            reflectivity: 0.55,
            specular_pow: 128.0,
            specular_str: 0.8,
        },
        // Foreground pearl sphere
        Sphere {
            center: Vec3::new(0.95, 0.35, -2.15),
            radius: 0.35,
            albedo: Vec3::new(0.92, 0.89, 0.84),
            reflectivity: 0.25,
            specular_pow: 64.0,
            specular_str: 0.5,
        },
        // Back left cobalt sphere
        Sphere {
            center: Vec3::new(-1.55, 0.55, -6.2),
            radius: 0.55,
            albedo: Vec3::new(0.18, 0.32, 0.78),
            reflectivity: 0.38,
            specular_pow: 72.0,
            specular_str: 0.6,
        },
        // Back right plum sphere
        Sphere {
            center: Vec3::new(1.55, 0.58, -6.5),
            radius: 0.58,
            albedo: Vec3::new(0.58, 0.24, 0.52),
            reflectivity: 0.35,
            specular_pow: 64.0,
            specular_str: 0.5,
        },
        // Small emerald accent
        Sphere {
            center: Vec3::new(-0.15, 0.28, -1.9),
            radius: 0.28,
            albedo: Vec3::new(0.20, 0.72, 0.42),
            reflectivity: 0.30,
            specular_pow: 80.0,
            specular_str: 0.55,
        },
        // Far center tall brass orb
        Sphere {
            center: Vec3::new(0.25, 0.65, -7.8),
            radius: 0.65,
            albedo: Vec3::new(0.78, 0.54, 0.30),
            reflectivity: 0.60,
            specular_pow: 140.0,
            specular_str: 0.75,
        },
        // Far left slate sphere
        Sphere {
            center: Vec3::new(-3.8, 1.3, -7.6),
            radius: 1.3,
            albedo: Vec3::new(0.32, 0.38, 0.46),
            reflectivity: 0.32,
            specular_pow: 60.0,
            specular_str: 0.5,
        },
        // Far right ivory sphere
        Sphere {
            center: Vec3::new(3.9, 1.1, -7.4),
            radius: 1.1,
            albedo: Vec3::new(0.88, 0.85, 0.78),
            reflectivity: 0.18,
            specular_pow: 40.0,
            specular_str: 0.35,
        },
    ]
}

fn intersect_scene(orig: Vec3, dir: Vec3, spheres: &[Sphere]) -> Option<Hit> {
    let mut best_t = 1e30f64;
    let mut best: Option<Hit> = None;

    // Ground plane y = 0
    if dir.y < -1e-6 {
        let t = -orig.y / dir.y;
        if t > 1e-4 && t < best_t {
            let p = orig.add(dir.mul(t));
            if p.x.abs() < 40.0 && p.z > -45.0 && p.z < 10.0 {
                best_t = t;
                let cx = p.x.floor() as i64;
                let cz = p.z.floor() as i64;
                let is_light = (cx + cz).rem_euclid(2) == 0;
                let albedo = if is_light {
                    Vec3::new(0.82, 0.80, 0.76)
                } else {
                    Vec3::new(0.18, 0.21, 0.26)
                };
                let refl = if is_light { 0.14 } else { 0.22 };
                best = Some(Hit {
                    t,
                    point: p,
                    normal: Vec3::new(0.0, 1.0, 0.0),
                    albedo,
                    reflectivity: refl,
                    specular_pow: 32.0,
                    specular_str: 0.2,
                });
            }
        }
    }

    for i in 0..spheres.len() {
        let s = spheres[i];
        let oc = orig.sub(s.center);
        let b = oc.dot(dir);
        let c = oc.dot(oc) - s.radius * s.radius;
        let disc = b * b - c;
        if disc > 0.0 {
            let sq = disc.sqrt();
            let mut t = -b - sq;
            if t <= 1e-4 {
                t = -b + sq;
            }
            if t > 1e-4 && t < best_t {
                best_t = t;
                let p = orig.add(dir.mul(t));
                let n = p.sub(s.center).mul(1.0 / s.radius);
                best = Some(Hit {
                    t,
                    point: p,
                    normal: n,
                    albedo: s.albedo,
                    reflectivity: s.reflectivity,
                    specular_pow: s.specular_pow,
                    specular_str: s.specular_str,
                });
            }
        }
    }

    best
}

fn sky_color(dir: Vec3) -> Vec3 {
    let t = (0.5 * (dir.y + 1.0)).clamp(0.0, 1.0);
    let horizon = Vec3::new(0.92, 0.90, 0.86);
    let zenith = Vec3::new(0.22, 0.40, 0.72);
    let base = horizon.mul(1.0 - t).add(zenith.mul(t));
    // Soft sun halo
    let sun_dir = Vec3::new(0.55, 0.48, -0.68).normalize();
    let sun_dot = dir.dot(sun_dir).max(0.0);
    let halo = sun_dot.powf(32.0) * 0.45 + sun_dot.powf(256.0) * 1.4;
    base.add(Vec3::new(1.0, 0.92, 0.76).mul(halo))
}

fn trace_ray(
    orig: Vec3,
    dir: Vec3,
    spheres: &[Sphere],
    lights: &[Light],
    depth: i32,
    ray_count: &mut u64,
) -> Vec3 {
    *ray_count += 1;
    let hit = match intersect_scene(orig, dir, spheres) {
        Some(h) => h,
        None => return sky_color(dir),
    };

    // Subtle distance fog blending into sky horizon
    let fog = (hit.t * 0.022).clamp(0.0, 1.0);
    let fog_color = Vec3::new(0.86, 0.87, 0.90);

    // Ambient lighting
    let hemi = 0.5 * (hit.normal.y + 1.0);
    let ambient = hit
        .albedo
        .mul_vec(Vec3::new(0.14, 0.16, 0.20).mul(hemi).add(Vec3::new(0.06, 0.06, 0.07)));

    let mut color = ambient;
    let view_dir = dir.mul(-1.0);
    let shadow_orig = hit.point.add(hit.normal.mul(1e-3));

    for i in 0..lights.len() {
        let l = lights[i];
        let to_light = l.pos.sub(hit.point);
        let dist = to_light.len();
        let ldir = to_light.mul(1.0 / dist);
        let ndotl = hit.normal.dot(ldir);
        if ndotl <= 0.0 {
            continue;
        }

        *ray_count += 1;
        let in_shadow = match intersect_scene(shadow_orig, ldir, spheres) {
            Some(sh) => sh.t < dist,
            None => false,
        };
        if !in_shadow {
            let atten = 1.0 / (1.0 + 0.015 * dist * dist);
            let diff = hit.albedo.mul_vec(l.color).mul(ndotl * atten);
            let half_vec = ldir.add(view_dir).normalize();
            let spec_ang = hit.normal.dot(half_vec).max(0.0);
            let spec = l.color.mul(spec_ang.powf(hit.specular_pow) * hit.specular_str * atten);
            color = color.add(diff).add(spec);
        }
    }

    if depth < MAX_DEPTH && hit.reflectivity > 0.01 {
        let rdir = dir.reflect(hit.normal).normalize();
        let refl_orig = hit.point.add(hit.normal.mul(1e-3));
        let refl_col = trace_ray(refl_orig, rdir, spheres, lights, depth + 1, ray_count);
        // Fresnel approximation (Schlick)
        let cos_theta = view_dir.dot(hit.normal).clamp(0.0, 1.0);
        let fresnel = hit.reflectivity + (1.0 - hit.reflectivity) * (1.0 - cos_theta).powf(5.0) * 0.5;
        color = color.mul(1.0 - fresnel).add(refl_col.mul(fresnel));
    }

    color.mul(1.0 - fog).add(fog_color.mul(fog))
}

fn to_byte(linear: f64) -> u8 {
    // Reinhard tone mapping + gamma 2.2
    let mapped = linear / (1.0 + linear);
    let gamma = mapped.max(0.0).powf(1.0 / 2.2);
    let v = (gamma * 255.0 + 0.5).clamp(0.0, 255.0);
    v as u8
}

fn fnv1a_bytes(data: &[u8]) -> u64 {
    let mut h: u64 = 0xcbf29ce484222325;
    for i in 0..data.len() {
        h ^= data[i] as u64;
        h = h.wrapping_mul(0x100000001b3);
    }
    h
}

fn main() {
    let args: Vec<String> = env::args().collect();
    let mut dump_path: Option<String> = None;
    let mut ai = 1usize;
    while ai + 1 < args.len() {
        if args[ai] == "--dump" {
            dump_path = Some(args[ai + 1].clone());
            ai += 2;
        } else {
            ai += 1;
        }
    }

    let spheres = build_scene();
    let lights = vec![
        Light {
            pos: Vec3::new(6.5, 9.0, 2.0),
            color: Vec3::new(2.2, 2.0, 1.75),
        },
        Light {
            pos: Vec3::new(-7.0, 5.5, 1.5),
            color: Vec3::new(0.65, 0.80, 1.15),
        },
    ];

    let cam_pos = Vec3::new(0.0, 1.85, 1.65);
    let target = Vec3::new(0.0, 0.85, -4.5);
    let forward = target.sub(cam_pos).normalize();
    let right = forward.cross(Vec3::new(0.0, 1.0, 0.0)).normalize();
    let up = right.cross(forward).normalize();
    let aspect = (WIDTH as f64) / (HEIGHT as f64);
    let fov_scale = (48.0f64.to_radians() * 0.5).tan();

    let mut pixels = vec![0u8; WIDTH * HEIGHT * 3];
    let mut ray_count: u64 = 0;
    let mut linear_sum = 0.0f64;

    let t0 = Instant::now();
    for y in 0..HEIGHT {
        for x in 0..WIDTH {
            let mut acc = Vec3::new(0.0, 0.0, 0.0);
            for sy in 0..SAMPLES {
                for sx in 0..SAMPLES {
                    let u = ((x as f64) + ((sx as f64) + 0.5) / (SAMPLES as f64)) / (WIDTH as f64);
                    let v = ((y as f64) + ((sy as f64) + 0.5) / (SAMPLES as f64)) / (HEIGHT as f64);
                    let px = (2.0 * u - 1.0) * aspect * fov_scale;
                    let py = (1.0 - 2.0 * v) * fov_scale;
                    let dir = forward.add(right.mul(px)).add(up.mul(py)).normalize();
                    acc = acc.add(trace_ray(cam_pos, dir, &spheres, &lights, 0, &mut ray_count));
                }
            }
            let inv = 1.0 / ((SAMPLES * SAMPLES) as f64);
            linear_sum += (acc.x + acc.y + acc.z) * inv;
            let idx = (y * WIDTH + x) * 3;
            pixels[idx] = to_byte(acc.x * inv);
            pixels[idx + 1] = to_byte(acc.y * inv);
            pixels[idx + 2] = to_byte(acc.z * inv);
        }
    }
    let elapsed_ns = t0.elapsed().as_nanos() as u64;

    let checksum = fnv1a_bytes(&pixels);
    let mut r_sum: u64 = 0;
    let mut g_sum: u64 = 0;
    let mut b_sum: u64 = 0;
    for i in 0..(WIDTH * HEIGHT) {
        r_sum += pixels[i * 3] as u64;
        g_sum += pixels[i * 3 + 1] as u64;
        b_sum += pixels[i * 3 + 2] as u64;
    }

    if let Some(path) = dump_path {
        let header = format!("P6\n{} {}\n255\n", WIDTH, HEIGHT);
        let mut out = Vec::with_capacity(header.len() + pixels.len());
        out.extend_from_slice(header.as_bytes());
        out.extend_from_slice(&pixels);
        fs::write(&path, &out).expect("failed to write PPM");
    }

    let mrays = (ray_count as f64) * 1000.0 / (elapsed_ns as f64);
    println!("WORKLOAD=02_raytracer");
    println!("TIME_NS={}", elapsed_ns);
    println!("THROUGHPUT={:.6}", mrays);
    println!("THROUGHPUT_UNIT=Mrays/s");
    println!("RAY_COUNT={}", ray_count);
    println!("LINEAR_SUM={:.12}", linear_sum);
    println!("RGB_SUM={},{},{}", r_sum, g_sum, b_sum);
    println!("CHECKSUM={:016x}:{}", checksum, ray_count);
}
