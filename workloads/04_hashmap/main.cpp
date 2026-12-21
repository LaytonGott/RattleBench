#include <chrono>
#include <cstdint>
#include <cstdio>
#include <limits>
#include <vector>

static constexpr size_t N = 800000;
static constexpr uint64_t EMPTY_KEY = std::numeric_limits<uint64_t>::max();

static inline uint64_t splitmix64(uint64_t x) {
    x += 0x9e3779b97f4a7c15ULL;
    x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9ULL;
    x = (x ^ (x >> 27)) * 0x94d049bb133111ebULL;
    return x ^ (x >> 31);
}

static inline uint64_t hash_key(uint64_t k) {
    uint64_t z = k * 0x9e3779b97f4a7c15ULL;
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
    return z ^ (z >> 27);
}

struct HashMapU64 {
    std::vector<uint64_t> keys;
    std::vector<uint64_t> vals;
    size_t len;
    size_t mask;

    explicit HashMapU64(size_t cap) : len(0) {
        size_t c = 16;
        while (c < cap) c <<= 1;
        keys.assign(c, EMPTY_KEY);
        vals.assign(c, 0);
        mask = c - 1;
    }

    void grow() {
        size_t new_cap = keys.size() * 2;
        size_t new_mask = new_cap - 1;
        std::vector<uint64_t> new_keys(new_cap, EMPTY_KEY);
        std::vector<uint64_t> new_vals(new_cap, 0);
        for (size_t i = 0; i < keys.size(); ++i) {
            uint64_t k = keys[i];
            if (k != EMPTY_KEY) {
                size_t idx = static_cast<size_t>(hash_key(k)) & new_mask;
                while (new_keys[idx] != EMPTY_KEY) {
                    idx = (idx + 1) & new_mask;
                }
                new_keys[idx] = k;
                new_vals[idx] = vals[i];
            }
        }
        keys.swap(new_keys);
        vals.swap(new_vals);
        mask = new_mask;
    }

    inline void insert(uint64_t key, uint64_t val) {
        if ((len + 1) * 10 > keys.size() * 7) {
            grow();
        }
        size_t idx = static_cast<size_t>(hash_key(key)) & mask;
        for (;;) {
            uint64_t cur = keys[idx];
            if (cur == EMPTY_KEY) {
                keys[idx] = key;
                vals[idx] = val;
                ++len;
                return;
            }
            if (cur == key) {
                vals[idx] = val;
                return;
            }
            idx = (idx + 1) & mask;
        }
    }

    inline bool get(uint64_t key, uint64_t& out) const {
        size_t idx = static_cast<size_t>(hash_key(key)) & mask;
        for (;;) {
            uint64_t cur = keys[idx];
            if (cur == key) {
                out = vals[idx];
                return true;
            }
            if (cur == EMPTY_KEY) return false;
            idx = (idx + 1) & mask;
        }
    }

    inline bool remove(uint64_t key) {
        size_t idx = static_cast<size_t>(hash_key(key)) & mask;
        for (;;) {
            uint64_t cur = keys[idx];
            if (cur == EMPTY_KEY) return false;
            if (cur == key) break;
            idx = (idx + 1) & mask;
        }
        size_t empty = idx;
        size_t scan = (idx + 1) & mask;
        for (;;) {
            uint64_t k = keys[scan];
            if (k == EMPTY_KEY) break;
            size_t home = static_cast<size_t>(hash_key(k)) & mask;
            size_t dist_scan = (scan - home) & mask;
            size_t dist_empty = (empty - home) & mask;
            if (dist_empty < dist_scan) {
                keys[empty] = k;
                vals[empty] = vals[scan];
                empty = scan;
            }
            scan = (scan + 1) & mask;
        }
        keys[empty] = EMPTY_KEY;
        --len;
        return true;
    }
};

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
    HashMapU64 map(16);
    uint64_t acc = 0;
    uint64_t v = 0;

    for (size_t i = 0; i < N; ++i) {
        map.insert(keys[i], static_cast<uint64_t>(i) ^ 0xA5A55A5AULL);
    }
    for (size_t i = 0; i < N * 2; ++i) {
        if (map.get(lookup1[i], v)) acc += v;
    }
    for (size_t i = 0; i < N; i += 2) {
        if (map.remove(keys[i])) acc += 1;
    }
    for (size_t j = 0; j < N / 2; ++j) {
        map.insert(reinsert_keys[j], static_cast<uint64_t>(j) * 31ULL);
    }
    for (size_t j = 0; j < N * 2; ++j) {
        if (map.get(lookup2[j], v)) acc += v;
    }
    auto t1 = std::chrono::steady_clock::now();
    uint64_t elapsed_ns = static_cast<uint64_t>(
        std::chrono::duration_cast<std::chrono::nanoseconds>(t1 - t0).count());

    double total_ops = static_cast<double>(N + 2 * N + N / 2 + N / 2 + 2 * N);
    double mops = total_ops * 1000.0 / static_cast<double>(elapsed_ns);

    std::printf("WORKLOAD=04_hashmap\n");
    std::printf("TIME_NS=%llu\n", static_cast<unsigned long long>(elapsed_ns));
    std::printf("THROUGHPUT=%.6f\n", mops);
    std::printf("THROUGHPUT_UNIT=Mops/s\n");
    std::printf("FINAL_LEN=%zu\n", map.len);
    std::printf("CHECKSUM=%016llx:%zu\n", static_cast<unsigned long long>(acc), map.len);
    return 0;
}
