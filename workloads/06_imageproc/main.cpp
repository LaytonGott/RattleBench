#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <string>
#include <utility>
#include <vector>

static constexpr size_t WIDTH = 1024;
static constexpr size_t HEIGHT = 1024;
static constexpr size_t PASSES = 6;

static inline uint64_t splitmix64(uint64_t& state) {
    state += 0x9e3779b97f4a7c15ULL;
    uint64_t z = state;
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
    return z ^ (z >> 31);
}

static inline uint8_t clamp_u8(int32_t v) {
    if (v < 0) return 0;
    if (v > 255) return 255;
    return static_cast<uint8_t>(v);
}

static inline size_t clamp_coord(int32_t v, int32_t max_v) {
    if (v < 0) return 0;
    if (v >= max_v) return static_cast<size_t>(max_v - 1);
    return static_cast<size_t>(v);
}

static inline uint32_t isqrt_u32(uint32_t n) {
    if (n == 0) return 0;
    uint32_t x = n;
    uint32_t y = (x + 1) / 2;
    while (y < x) {
        x = y;
        y = (x + n / x) / 2;
    }
    return x;
}

static std::vector<uint8_t> generate_image() {
    std::vector<uint8_t> img(WIDTH * HEIGHT * 3, 0);
    uint64_t rng = 0x20261219abcd0001ULL;
    for (size_t y = 0; y < HEIGHT; ++y) {
        for (size_t x = 0; x < WIDTH; ++x) {
            int64_t fx = static_cast<int64_t>(x) - 512;
            int64_t fy = static_cast<int64_t>(y) - 512;
            int64_t dist2 = fx * fx + fy * fy;
            int32_t r = static_cast<int32_t>((x * 200) / WIDTH) + static_cast<int32_t>((y * 40) / HEIGHT);
            int32_t g = static_cast<int32_t>((y * 170) / HEIGHT) + 40;
            int32_t b = 220 - static_cast<int32_t>((x * 130) / WIDTH);

            if (dist2 < 260 * 260 && dist2 > 210 * 210) {
                r = 245; g = 195; b = 70;
            } else if (dist2 < 140 * 140) {
                r = 42; g = 160; b = 185;
            }
            if (x > 110 && x < 340 && y > 120 && y < 380) {
                r = 218; g = 78; b = 56;
            }
            if (y > 760 && y < 920 && x > 120 && x < 904) {
                if (((x / 24) + (y / 24)) % 2 == 0) {
                    r = 235; g = 232; b = 226;
                } else {
                    r = 28; g = 34; b = 46;
                }
            }
            int32_t noise = static_cast<int32_t>(splitmix64(rng) & 15ULL) - 7;
            size_t idx = (y * WIDTH + x) * 3;
            img[idx] = clamp_u8(r + noise);
            img[idx + 1] = clamp_u8(g + noise);
            img[idx + 2] = clamp_u8(b + noise);
        }
    }
    return img;
}

static uint64_t process_pipeline(const std::vector<uint8_t>& src,
                                 std::vector<uint8_t>& tmp,
                                 std::vector<uint8_t>& blur,
                                 std::vector<uint8_t>& luma,
                                 std::vector<uint8_t>& dst) {
    int32_t w = static_cast<int32_t>(WIDTH);
    int32_t h = static_cast<int32_t>(HEIGHT);

    for (size_t y = 0; y < HEIGHT; ++y) {
        size_t row = y * WIDTH;
        for (size_t x = 0; x < WIDTH; ++x) {
            int32_t xi = static_cast<int32_t>(x);
            size_t x0 = clamp_coord(xi - 2, w);
            size_t x1 = clamp_coord(xi - 1, w);
            size_t x2 = x;
            size_t x3 = clamp_coord(xi + 1, w);
            size_t x4 = clamp_coord(xi + 2, w);
            for (size_t ch = 0; ch < 3; ++ch) {
                uint32_t s = static_cast<uint32_t>(src[(row + x0) * 3 + ch])
                           + 4u * static_cast<uint32_t>(src[(row + x1) * 3 + ch])
                           + 6u * static_cast<uint32_t>(src[(row + x2) * 3 + ch])
                           + 4u * static_cast<uint32_t>(src[(row + x3) * 3 + ch])
                           + static_cast<uint32_t>(src[(row + x4) * 3 + ch]);
                tmp[(row + x) * 3 + ch] = static_cast<uint8_t>((s + 8u) >> 4);
            }
        }
    }

    for (size_t y = 0; y < HEIGHT; ++y) {
        int32_t yi = static_cast<int32_t>(y);
        size_t r0 = clamp_coord(yi - 2, h) * WIDTH;
        size_t r1 = clamp_coord(yi - 1, h) * WIDTH;
        size_t r2 = y * WIDTH;
        size_t r3 = clamp_coord(yi + 1, h) * WIDTH;
        size_t r4 = clamp_coord(yi + 2, h) * WIDTH;
        for (size_t x = 0; x < WIDTH; ++x) {
            for (size_t ch = 0; ch < 3; ++ch) {
                uint32_t s = static_cast<uint32_t>(tmp[(r0 + x) * 3 + ch])
                           + 4u * static_cast<uint32_t>(tmp[(r1 + x) * 3 + ch])
                           + 6u * static_cast<uint32_t>(tmp[(r2 + x) * 3 + ch])
                           + 4u * static_cast<uint32_t>(tmp[(r3 + x) * 3 + ch])
                           + static_cast<uint32_t>(tmp[(r4 + x) * 3 + ch]);
                blur[(r2 + x) * 3 + ch] = static_cast<uint8_t>((s + 8u) >> 4);
            }
        }
    }

    for (size_t i = 0; i < WIDTH * HEIGHT; ++i) {
        uint32_t r = blur[i * 3];
        uint32_t g = blur[i * 3 + 1];
        uint32_t b = blur[i * 3 + 2];
        luma[i] = static_cast<uint8_t>((77u * r + 150u * g + 29u * b) >> 8);
    }

    uint64_t edge_sum = 0;
    for (size_t y = 0; y < HEIGHT; ++y) {
        int32_t yi = static_cast<int32_t>(y);
        size_t ym = clamp_coord(yi - 1, h) * WIDTH;
        size_t yc = y * WIDTH;
        size_t yp = clamp_coord(yi + 1, h) * WIDTH;
        for (size_t x = 0; x < WIDTH; ++x) {
            int32_t xi = static_cast<int32_t>(x);
            size_t xm = clamp_coord(xi - 1, w);
            size_t xp = clamp_coord(xi + 1, w);

            int32_t tl = luma[ym + xm];
            int32_t tc = luma[ym + x];
            int32_t tr = luma[ym + xp];
            int32_t ml = luma[yc + xm];
            int32_t mr = luma[yc + xp];
            int32_t bl = luma[yp + xm];
            int32_t bc = luma[yp + x];
            int32_t br = luma[yp + xp];

            int32_t gx = -tl + tr - 2 * ml + 2 * mr - bl + br;
            int32_t gy = -tl - 2 * tc - tr + bl + 2 * bc + br;
            uint32_t mag_sq = static_cast<uint32_t>(gx * gx + gy * gy);
            int32_t mag = static_cast<int32_t>(isqrt_u32(mag_sq));
            if (mag > 255) mag = 255;
            edge_sum += static_cast<uint64_t>(mag);

            size_t idx = (yc + x) * 3;
            int32_t edge_boost = mag / 2;
            dst[idx] = clamp_u8(static_cast<int32_t>(blur[idx]) + edge_boost);
            dst[idx + 1] = clamp_u8(static_cast<int32_t>(blur[idx + 1]) + (edge_boost * 3) / 4);
            dst[idx + 2] = clamp_u8(static_cast<int32_t>(blur[idx + 2]) - edge_boost / 3);
        }
    }
    return edge_sum;
}

static uint64_t fnv1a_bytes(const std::vector<uint8_t>& data) {
    uint64_t h = 0xcbf29ce484222325ULL;
    for (size_t i = 0; i < data.size(); ++i) {
        h ^= static_cast<uint64_t>(data[i]);
        h *= 0x100000001b3ULL;
    }
    return h;
}

static void write_ppm(const std::string& path, const std::vector<uint8_t>& pixels) {
    std::ofstream ofs(path, std::ios::binary);
    ofs << "P6\n" << WIDTH << " " << HEIGHT << "\n255\n";
    ofs.write(reinterpret_cast<const char*>(pixels.data()), static_cast<std::streamsize>(pixels.size()));
}

int main(int argc, char** argv) {
    std::string dump_in, dump_out;
    for (int i = 1; i + 1 < argc; ++i) {
        if (std::strcmp(argv[i], "--dump-in") == 0) {
            dump_in = argv[i + 1];
            ++i;
        } else if (std::strcmp(argv[i], "--dump-out") == 0) {
            dump_out = argv[i + 1];
            ++i;
        }
    }

    auto img = generate_image();
    std::vector<uint8_t> src = img;
    std::vector<uint8_t> tmp(WIDTH * HEIGHT * 3, 0);
    std::vector<uint8_t> blur(WIDTH * HEIGHT * 3, 0);
    std::vector<uint8_t> luma(WIDTH * HEIGHT, 0);
    std::vector<uint8_t> dst(WIDTH * HEIGHT * 3, 0);
    uint64_t total_edge_sum = 0;

    auto t0 = std::chrono::steady_clock::now();
    for (size_t p = 0; p < PASSES; ++p) {
        total_edge_sum += process_pipeline(src, tmp, blur, luma, dst);
        src.swap(dst);
    }
    auto t1 = std::chrono::steady_clock::now();
    uint64_t elapsed_ns = static_cast<uint64_t>(
        std::chrono::duration_cast<std::chrono::nanoseconds>(t1 - t0).count());

    uint64_t checksum = fnv1a_bytes(src);
    if (!dump_in.empty()) write_ppm(dump_in, img);
    if (!dump_out.empty()) write_ppm(dump_out, src);

    double mpix_per_sec = static_cast<double>(WIDTH * HEIGHT * PASSES) * 1000.0 / static_cast<double>(elapsed_ns);
    std::printf("WORKLOAD=06_imageproc\n");
    std::printf("TIME_NS=%llu\n", static_cast<unsigned long long>(elapsed_ns));
    std::printf("THROUGHPUT=%.6f\n", mpix_per_sec);
    std::printf("THROUGHPUT_UNIT=Mpix/s\n");
    std::printf("EDGE_SUM=%llu\n", static_cast<unsigned long long>(total_edge_sum));
    std::printf("CHECKSUM=%016llx:%llu\n",
                static_cast<unsigned long long>(checksum),
                static_cast<unsigned long long>(total_edge_sum));
    return 0;
}
