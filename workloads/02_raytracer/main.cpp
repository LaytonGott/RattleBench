#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <string>
#include <vector>

static constexpr size_t WIDTH = 640;
static constexpr size_t HEIGHT = 360;
static constexpr int MAX_DEPTH = 4;
static constexpr size_t SAMPLES = 2;

struct Vec3 {
    double x, y, z;
    Vec3(double x_ = 0.0, double y_ = 0.0, double z_ = 0.0) : x(x_), y(y_), z(z_) {}
    Vec3 add(const Vec3& o) const { return Vec3(x + o.x, y + o.y, z + o.z); }
    Vec3 sub(const Vec3& o) const { return Vec3(x - o.x, y - o.y, z - o.z); }
    Vec3 mul(double s) const { return Vec3(x * s, y * s, z * s); }
    Vec3 mul_vec(const Vec3& o) const { return Vec3(x * o.x, y * o.y, z * o.z); }
    double dot(const Vec3& o) const { return x * o.x + y * o.y + z * o.z; }
    Vec3 cross(const Vec3& o) const {
        return Vec3(y * o.z - z * o.y, z * o.x - x * o.z, x * o.y - y * o.x);
    }
    double len() const { return std::sqrt(dot(*this)); }
    Vec3 normalize() const {
        double l = len();
        return l > 0.0 ? mul(1.0 / l) : *this;
    }
    Vec3 reflect(const Vec3& n) const { return sub(n.mul(2.0 * dot(n))); }
};

struct Sphere {
    Vec3 center;
    double radius;
    Vec3 albedo;
    double reflectivity;
    double specular_pow;
    double specular_str;
};

struct Hit {
    double t;
    Vec3 point;
    Vec3 normal;
    Vec3 albedo;
    double reflectivity;
    double specular_pow;
    double specular_str;
};

struct Light {
    Vec3 pos;
    Vec3 color;
};

static std::vector<Sphere> build_scene() {
    return {
        {Vec3(0.0, 1.15, -4.5), 1.15, Vec3(0.92, 0.95, 1.0), 0.78, 180.0, 0.9},
        {Vec3(-2.15, 0.85, -3.7), 0.85, Vec3(0.86, 0.36, 0.24), 0.20, 48.0, 0.45},
        {Vec3(2.05, 0.95, -4.0), 0.95, Vec3(0.16, 0.62, 0.64), 0.42, 96.0, 0.65},
        {Vec3(-0.95, 0.42, -2.35), 0.42, Vec3(0.94, 0.68, 0.22), 0.55, 128.0, 0.8},
        {Vec3(0.95, 0.35, -2.15), 0.35, Vec3(0.92, 0.89, 0.84), 0.25, 64.0, 0.5},
        {Vec3(-1.55, 0.55, -6.2), 0.55, Vec3(0.18, 0.32, 0.78), 0.38, 72.0, 0.6},
        {Vec3(1.55, 0.58, -6.5), 0.58, Vec3(0.58, 0.24, 0.52), 0.35, 64.0, 0.5},
        {Vec3(-0.15, 0.28, -1.9), 0.28, Vec3(0.20, 0.72, 0.42), 0.30, 80.0, 0.55},
        {Vec3(0.25, 0.65, -7.8), 0.65, Vec3(0.78, 0.54, 0.30), 0.60, 140.0, 0.75},
        {Vec3(-3.8, 1.3, -7.6), 1.3, Vec3(0.32, 0.38, 0.46), 0.32, 60.0, 0.5},
        {Vec3(3.9, 1.1, -7.4), 1.1, Vec3(0.88, 0.85, 0.78), 0.18, 40.0, 0.35},
    };
}

static inline int64_t rem_euclid_2(int64_t v) {
    int64_t r = v % 2;
    return r < 0 ? r + 2 : r;
}

static bool intersect_scene(const Vec3& orig, const Vec3& dir,
                            const std::vector<Sphere>& spheres, Hit& out) {
    double best_t = 1e30;
    bool found = false;

    if (dir.y < -1e-6) {
        double t = -orig.y / dir.y;
        if (t > 1e-4 && t < best_t) {
            Vec3 p = orig.add(dir.mul(t));
            if (std::fabs(p.x) < 40.0 && p.z > -45.0 && p.z < 10.0) {
                best_t = t;
                int64_t cx = static_cast<int64_t>(std::floor(p.x));
                int64_t cz = static_cast<int64_t>(std::floor(p.z));
                bool is_light = rem_euclid_2(cx + cz) == 0;
                Vec3 albedo = is_light ? Vec3(0.82, 0.80, 0.76) : Vec3(0.18, 0.21, 0.26);
                double refl = is_light ? 0.14 : 0.22;
                out = {t, p, Vec3(0.0, 1.0, 0.0), albedo, refl, 32.0, 0.2};
                found = true;
            }
        }
    }

    for (size_t i = 0; i < spheres.size(); ++i) {
        const Sphere& s = spheres[i];
        Vec3 oc = orig.sub(s.center);
        double b = oc.dot(dir);
        double c = oc.dot(oc) - s.radius * s.radius;
        double disc = b * b - c;
        if (disc > 0.0) {
            double sq = std::sqrt(disc);
            double t = -b - sq;
            if (t <= 1e-4) t = -b + sq;
            if (t > 1e-4 && t < best_t) {
                best_t = t;
                Vec3 p = orig.add(dir.mul(t));
                Vec3 n = p.sub(s.center).mul(1.0 / s.radius);
                out = {t, p, n, s.albedo, s.reflectivity, s.specular_pow, s.specular_str};
                found = true;
            }
        }
    }

    return found;
}

static inline double clamp01(double v) {
    return v < 0.0 ? 0.0 : (v > 1.0 ? 1.0 : v);
}

static Vec3 sky_color(const Vec3& dir) {
    double t = clamp01(0.5 * (dir.y + 1.0));
    Vec3 horizon(0.92, 0.90, 0.86);
    Vec3 zenith(0.22, 0.40, 0.72);
    Vec3 base = horizon.mul(1.0 - t).add(zenith.mul(t));
    Vec3 sun_dir = Vec3(0.55, 0.48, -0.68).normalize();
    double sun_dot = std::max(0.0, dir.dot(sun_dir));
    double halo = std::pow(sun_dot, 32.0) * 0.45 + std::pow(sun_dot, 256.0) * 1.4;
    return base.add(Vec3(1.0, 0.92, 0.76).mul(halo));
}

static Vec3 trace_ray(const Vec3& orig, const Vec3& dir,
                      const std::vector<Sphere>& spheres,
                      const std::vector<Light>& lights,
                      int depth, uint64_t& ray_count) {
    ++ray_count;
    Hit hit;
    if (!intersect_scene(orig, dir, spheres, hit)) {
        return sky_color(dir);
    }

    double fog = clamp01(hit.t * 0.022);
    Vec3 fog_color(0.86, 0.87, 0.90);

    double hemi = 0.5 * (hit.normal.y + 1.0);
    Vec3 ambient = hit.albedo.mul_vec(
        Vec3(0.14, 0.16, 0.20).mul(hemi).add(Vec3(0.06, 0.06, 0.07)));

    Vec3 color = ambient;
    Vec3 view_dir = dir.mul(-1.0);
    Vec3 shadow_orig = hit.point.add(hit.normal.mul(1e-3));

    for (size_t i = 0; i < lights.size(); ++i) {
        const Light& l = lights[i];
        Vec3 to_light = l.pos.sub(hit.point);
        double dist = to_light.len();
        Vec3 ldir = to_light.mul(1.0 / dist);
        double ndotl = hit.normal.dot(ldir);
        if (ndotl <= 0.0) continue;

        ++ray_count;
        Hit sh;
        bool in_shadow = intersect_scene(shadow_orig, ldir, spheres, sh) && sh.t < dist;
        if (!in_shadow) {
            double atten = 1.0 / (1.0 + 0.015 * dist * dist);
            Vec3 diff = hit.albedo.mul_vec(l.color).mul(ndotl * atten);
            Vec3 half_vec = ldir.add(view_dir).normalize();
            double spec_ang = std::max(0.0, hit.normal.dot(half_vec));
            Vec3 spec = l.color.mul(std::pow(spec_ang, hit.specular_pow) * hit.specular_str * atten);
            color = color.add(diff).add(spec);
        }
    }

    if (depth < MAX_DEPTH && hit.reflectivity > 0.01) {
        Vec3 rdir = dir.reflect(hit.normal).normalize();
        Vec3 refl_orig = hit.point.add(hit.normal.mul(1e-3));
        Vec3 refl_col = trace_ray(refl_orig, rdir, spheres, lights, depth + 1, ray_count);
        double cos_theta = clamp01(view_dir.dot(hit.normal));
        double fresnel = hit.reflectivity + (1.0 - hit.reflectivity) * std::pow(1.0 - cos_theta, 5.0) * 0.5;
        color = color.mul(1.0 - fresnel).add(refl_col.mul(fresnel));
    }

    return color.mul(1.0 - fog).add(fog_color.mul(fog));
}

static inline uint8_t to_byte(double linear) {
    double mapped = linear / (1.0 + linear);
    double gamma = std::pow(std::max(0.0, mapped), 1.0 / 2.2);
    double v = std::clamp(gamma * 255.0 + 0.5, 0.0, 255.0);
    return static_cast<uint8_t>(v);
}

static uint64_t fnv1a_bytes(const std::vector<uint8_t>& data) {
    uint64_t h = 0xcbf29ce484222325ULL;
    for (size_t i = 0; i < data.size(); ++i) {
        h ^= static_cast<uint64_t>(data[i]);
        h *= 0x100000001b3ULL;
    }
    return h;
}

int main(int argc, char** argv) {
    std::string dump_path;
    for (int i = 1; i + 1 < argc; ++i) {
        if (std::strcmp(argv[i], "--dump") == 0) {
            dump_path = argv[i + 1];
            ++i;
        }
    }

    auto spheres = build_scene();
    std::vector<Light> lights = {
        {Vec3(6.5, 9.0, 2.0), Vec3(2.2, 2.0, 1.75)},
        {Vec3(-7.0, 5.5, 1.5), Vec3(0.65, 0.80, 1.15)},
    };

    Vec3 cam_pos(0.0, 1.85, 1.65);
    Vec3 target(0.0, 0.85, -4.5);
    Vec3 forward = target.sub(cam_pos).normalize();
    Vec3 right = forward.cross(Vec3(0.0, 1.0, 0.0)).normalize();
    Vec3 up = right.cross(forward).normalize();
    double aspect = static_cast<double>(WIDTH) / static_cast<double>(HEIGHT);
    const double pi = 3.14159265358979323846;
    double fov_scale = std::tan((48.0 * pi / 180.0) * 0.5);

    std::vector<uint8_t> pixels(WIDTH * HEIGHT * 3, 0);
    uint64_t ray_count = 0;
    double linear_sum = 0.0;

    auto t0 = std::chrono::steady_clock::now();
    for (size_t y = 0; y < HEIGHT; ++y) {
        for (size_t x = 0; x < WIDTH; ++x) {
            Vec3 acc(0.0, 0.0, 0.0);
            for (size_t sy = 0; sy < SAMPLES; ++sy) {
                for (size_t sx = 0; sx < SAMPLES; ++sx) {
                    double u = (static_cast<double>(x) + (static_cast<double>(sx) + 0.5) / static_cast<double>(SAMPLES)) / static_cast<double>(WIDTH);
                    double v = (static_cast<double>(y) + (static_cast<double>(sy) + 0.5) / static_cast<double>(SAMPLES)) / static_cast<double>(HEIGHT);
                    double px = (2.0 * u - 1.0) * aspect * fov_scale;
                    double py = (1.0 - 2.0 * v) * fov_scale;
                    Vec3 dir = forward.add(right.mul(px)).add(up.mul(py)).normalize();
                    acc = acc.add(trace_ray(cam_pos, dir, spheres, lights, 0, ray_count));
                }
            }
            double inv = 1.0 / static_cast<double>(SAMPLES * SAMPLES);
            linear_sum += (acc.x + acc.y + acc.z) * inv;
            size_t idx = (y * WIDTH + x) * 3;
            pixels[idx] = to_byte(acc.x * inv);
            pixels[idx + 1] = to_byte(acc.y * inv);
            pixels[idx + 2] = to_byte(acc.z * inv);
        }
    }
    auto t1 = std::chrono::steady_clock::now();
    uint64_t elapsed_ns = static_cast<uint64_t>(
        std::chrono::duration_cast<std::chrono::nanoseconds>(t1 - t0).count());

    uint64_t checksum = fnv1a_bytes(pixels);
    uint64_t r_sum = 0, g_sum = 0, b_sum = 0;
    for (size_t i = 0; i < WIDTH * HEIGHT; ++i) {
        r_sum += pixels[i * 3];
        g_sum += pixels[i * 3 + 1];
        b_sum += pixels[i * 3 + 2];
    }

    if (!dump_path.empty()) {
        std::ofstream ofs(dump_path, std::ios::binary);
        ofs << "P6\n" << WIDTH << " " << HEIGHT << "\n255\n";
        ofs.write(reinterpret_cast<const char*>(pixels.data()), static_cast<std::streamsize>(pixels.size()));
    }

    double mrays = static_cast<double>(ray_count) * 1000.0 / static_cast<double>(elapsed_ns);
    std::printf("WORKLOAD=02_raytracer\n");
    std::printf("TIME_NS=%llu\n", static_cast<unsigned long long>(elapsed_ns));
    std::printf("THROUGHPUT=%.6f\n", mrays);
    std::printf("THROUGHPUT_UNIT=Mrays/s\n");
    std::printf("RAY_COUNT=%llu\n", static_cast<unsigned long long>(ray_count));
    std::printf("LINEAR_SUM=%.12f\n", linear_sum);
    std::printf("RGB_SUM=%llu,%llu,%llu\n",
                static_cast<unsigned long long>(r_sum),
                static_cast<unsigned long long>(g_sum),
                static_cast<unsigned long long>(b_sum));
    std::printf("CHECKSUM=%016llx:%llu\n",
                static_cast<unsigned long long>(checksum),
                static_cast<unsigned long long>(ray_count));
    return 0;
}
