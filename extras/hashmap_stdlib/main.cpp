#include <chrono>
#include <cstdint>
#include <cstdio>
#include <unordered_map>
#include <vector>

static constexpr size_t N = 800000;

static inline uint64_t splitmix64(uint64_t x) {
    x += 0x9e3779b97f4a7c15ULL;
    x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9ULL;
    x = (x ^ (x >> 27)) * 0x94d049bb133111ebULL;
    return x ^ (x >> 31);
}

int main() {
    std::vector<uint64_t> keys(N);
    std::vector<uint64_t> reinsert_keys(N / 2);
    std::vector<uint64_t> lookup1(N * 2);
    std::vector<uint64_t> lookup2(N * 2);

    for (size_t i = 0; i < N; ++i) {
        keys[i] = splitmix64(i) & 0xFFFFFFFFFFFFFFFEULL;
    }
    for (size_t i = 0; i < N / 2; ++i) {
        reinsert_keys[i] = splitmix64(N + i) & 0xFFFFFFFFFFFFFFFEULL;
    }
    for (size_t i = 0; i < N * 2; ++i) {
        uint64_t r = splitmix64(2 * N + i);
        lookup1[i] = ((i & 1) == 0) ? keys[r % N] : (r & 0xFFFFFFFFFFFFFFFEULL);
    }
    for (size_t i = 0; i < N * 2; ++i) {
        uint64_t r = splitmix64(5 * N + i);
        lookup2[i] = ((i & 1) == 0) ? keys[r % N] : reinsert_keys[r % (N / 2)];
    }

    auto t0 = std::chrono::steady_clock::now();
    std::unordered_map<uint64_t, uint64_t> map;
    uint64_t acc = 0;

    for (size_t i = 0; i < N; ++i) {
        map[keys[i]] = static_cast<uint64_t>(i) ^ 0xA5A55A5AULL;
    }
    for (size_t i = 0; i < N * 2; ++i) {
        auto it = map.find(lookup1[i]);
        if (it != map.end()) acc += it->second;
    }
    for (size_t i = 0; i < N; i += 2) {
        if (map.erase(keys[i]) > 0) acc += 1;
    }
    for (size_t j = 0; j < N / 2; ++j) {
        map[reinsert_keys[j]] = static_cast<uint64_t>(j) * 31ULL;
    }
    for (size_t j = 0; j < N * 2; ++j) {
        auto it = map.find(lookup2[j]);
        if (it != map.end()) acc += it->second;
    }
    auto t1 = std::chrono::steady_clock::now();
    uint64_t elapsed_ns = static_cast<uint64_t>(
        std::chrono::duration_cast<std::chrono::nanoseconds>(t1 - t0).count());

    double total_ops = static_cast<double>(N + 2 * N + N / 2 + N / 2 + 2 * N);
    double mops = total_ops * 1000.0 / static_cast<double>(elapsed_ns);

    std::printf("WORKLOAD=extra_hashmap_stdlib\n");
    std::printf("TIME_NS=%llu\n", static_cast<unsigned long long>(elapsed_ns));
    std::printf("THROUGHPUT=%.6f\n", mops);
    std::printf("THROUGHPUT_UNIT=Mops/s\n");
    std::printf("FINAL_LEN=%zu\n", map.size());
    std::printf("CHECKSUM=%016llx:%zu\n", static_cast<unsigned long long>(acc), map.size());
    return 0;
}
