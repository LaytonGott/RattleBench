#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <utility>
#include <vector>

static constexpr size_t N = 3000000;

static inline uint64_t splitmix64(uint64_t& state) {
    state += 0x9e3779b97f4a7c15ULL;
    uint64_t z = state;
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
    return z ^ (z >> 31);
}

int main() {
    uint64_t rng = 0xdeadbeefcafebabeULL;
    std::vector<uint64_t> data(N, 0);

    size_t half = N / 2;
    size_t three_quarter = (N * 3) / 4;
    for (size_t i = 0; i < half; ++i) {
        data[i] = splitmix64(rng);
    }
    for (size_t i = half; i < three_quarter; ++i) {
        data[i] = static_cast<uint64_t>(i) * 17ULL;
    }
    for (size_t k = 0; k < N / 40; ++k) {
        size_t i = half + static_cast<size_t>(splitmix64(rng) % (three_quarter - half));
        size_t j = half + static_cast<size_t>(splitmix64(rng) % (three_quarter - half));
        std::swap(data[i], data[j]);
    }
    for (size_t i = three_quarter; i < N; ++i) {
        data[i] = splitmix64(rng) & 0xffULL;
    }

    auto t0 = std::chrono::steady_clock::now();
    std::sort(data.begin(), data.end());
    auto t1 = std::chrono::steady_clock::now();
    uint64_t elapsed_ns = static_cast<uint64_t>(
        std::chrono::duration_cast<std::chrono::nanoseconds>(t1 - t0).count());

    bool sorted_ok = true;
    uint64_t hash = 0xcbf29ce484222325ULL;
    for (size_t i = 0; i < N; ++i) {
        if (i > 0 && data[i] < data[i - 1]) sorted_ok = false;
        hash ^= data[i];
        hash *= 0x100000001b3ULL;
    }

    double melem = static_cast<double>(N) * 1000.0 / static_cast<double>(elapsed_ns);
    std::printf("WORKLOAD=extra_sort_stdlib\n");
    std::printf("TIME_NS=%llu\n", static_cast<unsigned long long>(elapsed_ns));
    std::printf("THROUGHPUT=%.6f\n", melem);
    std::printf("THROUGHPUT_UNIT=Melem/s\n");
    std::printf("SORTED_OK=%d\n", sorted_ok ? 1 : 0);
    std::printf("CHECKSUM=%016llx:%d\n", static_cast<unsigned long long>(hash), sorted_ok ? 1 : 0);
    return 0;
}
