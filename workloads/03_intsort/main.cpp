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

static void insertion_sort(std::vector<uint64_t>& a, size_t lo, size_t hi) {
    for (size_t i = lo + 1; i < hi; ++i) {
        uint64_t key = a[i];
        size_t j = i;
        while (j > lo && a[j - 1] > key) {
            a[j] = a[j - 1];
            --j;
        }
        a[j] = key;
    }
}

static void sift_down(std::vector<uint64_t>& a, size_t lo, size_t len, size_t root) {
    for (;;) {
        size_t left = 2 * root + 1;
        if (left >= len) break;
        size_t largest = left;
        size_t right = left + 1;
        if (right < len && a[lo + right] > a[lo + left]) largest = right;
        if (a[lo + root] >= a[lo + largest]) break;
        std::swap(a[lo + root], a[lo + largest]);
        root = largest;
    }
}

static void heap_sort(std::vector<uint64_t>& a, size_t lo, size_t hi) {
    size_t len = hi - lo;
    if (len <= 1) return;
    for (size_t start = len / 2; start > 0;) {
        --start;
        sift_down(a, lo, len, start);
    }
    for (size_t end = len; end > 1;) {
        --end;
        std::swap(a[lo], a[lo + end]);
        sift_down(a, lo, end, 0);
    }
}

static inline uint64_t median_of_three(std::vector<uint64_t>& a, size_t lo, size_t mid, size_t hi) {
    if (a[mid] < a[lo]) std::swap(a[lo], a[mid]);
    if (a[hi] < a[lo]) std::swap(a[lo], a[hi]);
    if (a[hi] < a[mid]) std::swap(a[mid], a[hi]);
    return a[mid];
}

static void introsort_impl(std::vector<uint64_t>& a, size_t lo, size_t hi, uint32_t depth_limit) {
    while (hi - lo > 16) {
        if (depth_limit == 0) {
            heap_sort(a, lo, hi);
            return;
        }
        --depth_limit;

        size_t mid = lo + (hi - lo) / 2;
        uint64_t pivot = median_of_three(a, lo, mid, hi - 1);

        size_t i = lo;
        size_t j = hi - 1;
        for (;;) {
            while (a[i] < pivot) ++i;
            while (a[j] > pivot) --j;
            if (i >= j) break;
            std::swap(a[i], a[j]);
            ++i;
            --j;
        }
        size_t split = j + 1;

        if (split - lo < hi - split) {
            introsort_impl(a, lo, split, depth_limit);
            lo = split;
        } else {
            introsort_impl(a, split, hi, depth_limit);
            hi = split;
        }
    }
    insertion_sort(a, lo, hi);
}

static void introsort(std::vector<uint64_t>& a) {
    size_t n = a.size();
    if (n <= 1) return;
    uint32_t depth_limit = 0;
    for (size_t x = n; x > 1; x >>= 1) ++depth_limit;
    introsort_impl(a, 0, n, depth_limit * 2);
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
    introsort(data);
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
    std::printf("WORKLOAD=03_intsort\n");
    std::printf("TIME_NS=%llu\n", static_cast<unsigned long long>(elapsed_ns));
    std::printf("THROUGHPUT=%.6f\n", melem);
    std::printf("THROUGHPUT_UNIT=Melem/s\n");
    std::printf("SORTED_OK=%d\n", sorted_ok ? 1 : 0);
    std::printf("CHECKSUM=%016llx:%d\n", static_cast<unsigned long long>(hash), sorted_ok ? 1 : 0);
    return 0;
}
