#include <chrono>
#include <cstdint>
#include <cstdio>
#include <vector>

static constexpr size_t N = 896;

static inline uint64_t splitmix64(uint64_t& state) {
    state += 0x9e3779b97f4a7c15ULL;
    uint64_t z = state;
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
    return z ^ (z >> 31);
}

static inline double rand_f64(uint64_t& state) {
    double r = static_cast<double>(splitmix64(state) >> 11);
    return (r * (1.0 / 9007199254740992.0)) * 2.0 - 1.0;
}

static void matmul_ikj(const std::vector<double>& a,
                       const std::vector<double>& b,
                       std::vector<double>& c,
                       size_t n) {
    for (size_t i = 0; i < n; ++i) {
        size_t row_i = i * n;
        for (size_t k = 0; k < n; ++k) {
            double aik = a[row_i + k];
            size_t row_k = k * n;
            for (size_t j = 0; j < n; ++j) {
                c[row_i + j] += aik * b[row_k + j];
            }
        }
    }
}

int main() {
    size_t total = N * N;
    uint64_t rng = 0x123456789abcdef0ULL;
    std::vector<double> a(total, 0.0);
    std::vector<double> b(total, 0.0);
    std::vector<double> c(total, 0.0);

    for (size_t i = 0; i < total; ++i) {
        a[i] = rand_f64(rng);
        b[i] = rand_f64(rng);
    }

    auto t0 = std::chrono::steady_clock::now();
    matmul_ikj(a, b, c, N);
    auto t1 = std::chrono::steady_clock::now();
    uint64_t elapsed_ns = static_cast<uint64_t>(
        std::chrono::duration_cast<std::chrono::nanoseconds>(t1 - t0).count());

    double trace = 0.0;
    double frob_sq = 0.0;
    for (size_t i = 0; i < N; ++i) {
        trace += c[i * N + i];
    }
    for (size_t i = 0; i < total; ++i) {
        double v = c[i];
        frob_sq += v * v;
    }

    double flops = 2.0 * static_cast<double>(N) * static_cast<double>(N) * static_cast<double>(N);
    double gflops = flops / static_cast<double>(elapsed_ns);

    std::printf("WORKLOAD=01_matmul\n");
    std::printf("TIME_NS=%llu\n", static_cast<unsigned long long>(elapsed_ns));
    std::printf("THROUGHPUT=%.6f\n", gflops);
    std::printf("THROUGHPUT_UNIT=GFLOP/s\n");
    std::printf("TRACE=%.12f\n", trace);
    std::printf("FROB_SQ=%.12f\n", frob_sq);
    std::printf("CHECKSUM=%.6f:%.6f\n", trace, frob_sq);
    return 0;
}
