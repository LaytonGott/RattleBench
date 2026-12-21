#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <limits>
#include <vector>

static constexpr size_t CORPUS_TARGET_BYTES = 36 * 1024 * 1024;
static constexpr size_t VOCAB_SIZE = 4096;

static inline uint64_t splitmix64(uint64_t& state) {
    state += 0x9e3779b97f4a7c15ULL;
    uint64_t z = state;
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
    return z ^ (z >> 31);
}

static std::vector<uint8_t> generate_corpus() {
    uint64_t rng = 0x517cc1b727220a95ULL;
    const char* alphabet = "abcdefghijklmnopqrstuvwxyz";
    std::vector<std::vector<uint8_t>> vocab;
    vocab.reserve(VOCAB_SIZE);
    for (size_t i = 0; i < VOCAB_SIZE; ++i) {
        size_t len = 3 + static_cast<size_t>(splitmix64(rng) % 9);
        std::vector<uint8_t> w;
        w.reserve(len);
        bool capitalize = (i % 7) == 0;
        for (size_t j = 0; j < len; ++j) {
            uint8_t ch = static_cast<uint8_t>(alphabet[splitmix64(rng) % 26]);
            w.push_back((capitalize && j == 0) ? static_cast<uint8_t>(ch - 32) : ch);
        }
        vocab.push_back(std::move(w));
    }

    std::vector<uint8_t> corpus;
    corpus.reserve(CORPUS_TARGET_BYTES + 64);
    size_t word_in_line = 0;
    uint64_t line_no = 1;
    const char* prefix = "[2026-12-19] info seq=";
    while (corpus.size() < CORPUS_TARGET_BYTES) {
        if (word_in_line == 0) {
            corpus.insert(corpus.end(), prefix, prefix + 22);
            uint64_t tmp = line_no;
            uint8_t buf[8];
            for (int p = 7; p >= 0; --p) {
                buf[p] = static_cast<uint8_t>('0' + (tmp % 10));
                tmp /= 10;
            }
            corpus.insert(corpus.end(), buf, buf + 8);
            corpus.push_back(':');
            corpus.push_back(' ');
            ++line_no;
        }
        uint64_t r = splitmix64(rng);
        double u = static_cast<double>(r) / static_cast<double>(std::numeric_limits<uint64_t>::max());
        size_t idx = static_cast<size_t>((u * u * u) * static_cast<double>(VOCAB_SIZE));
        size_t wi = idx < VOCAB_SIZE ? idx : VOCAB_SIZE - 1;
        corpus.insert(corpus.end(), vocab[wi].begin(), vocab[wi].end());
        ++word_in_line;

        uint64_t sep = splitmix64(rng) & 31;
        if (word_in_line >= 12) {
            corpus.push_back('.');
            corpus.push_back('\n');
            word_in_line = 0;
        } else if (sep == 0) {
            corpus.push_back(',');
            corpus.push_back(' ');
        } else if (sep == 1) {
            corpus.push_back(';');
            corpus.push_back(' ');
        } else if (sep == 2) {
            corpus.push_back(' ');
            corpus.push_back('-');
            corpus.push_back(' ');
        } else {
            corpus.push_back(' ');
        }
    }
    return corpus;
}

struct Entry {
    uint64_t hash;
    uint32_t offset;
    uint32_t len;
    uint64_t count;
};

static inline uint8_t ascii_lower(uint8_t b) {
    return (b >= 'A' && b <= 'Z') ? static_cast<uint8_t>(b | 32) : b;
}

static inline bool is_ascii_alpha(uint8_t b) {
    return (b >= 'a' && b <= 'z') || (b >= 'A' && b <= 'Z');
}

static inline bool eq_ignore_ascii_case(const uint8_t* data, size_t off1, size_t off2, size_t len) {
    for (size_t k = 0; k < len; ++k) {
        if (ascii_lower(data[off1 + k]) != ascii_lower(data[off2 + k])) return false;
    }
    return true;
}

static int lex_cmp_ignore_case(const uint8_t* data, const Entry& e1, const Entry& e2) {
    size_t min_len = e1.len < e2.len ? e1.len : e2.len;
    for (size_t k = 0; k < min_len; ++k) {
        uint8_t a = ascii_lower(data[e1.offset + k]);
        uint8_t b = ascii_lower(data[e2.offset + k]);
        if (a < b) return -1;
        if (a > b) return 1;
    }
    if (e1.len < e2.len) return -1;
    if (e1.len > e2.len) return 1;
    return 0;
}

struct WordTable {
    std::vector<Entry> entries;
    size_t len;
    size_t mask;

    explicit WordTable(size_t cap) : len(0) {
        size_t c = 1024;
        while (c < cap) c <<= 1;
        entries.assign(c, {0, 0, 0, 0});
        mask = c - 1;
    }

    void grow() {
        size_t new_cap = entries.size() * 2;
        size_t new_mask = new_cap - 1;
        std::vector<Entry> new_entries(new_cap, {0, 0, 0, 0});
        for (size_t i = 0; i < entries.size(); ++i) {
            Entry e = entries[i];
            if (e.count != 0) {
                size_t idx = static_cast<size_t>(e.hash) & new_mask;
                while (new_entries[idx].count != 0) {
                    idx = (idx + 1) & new_mask;
                }
                new_entries[idx] = e;
            }
        }
        entries.swap(new_entries);
        mask = new_mask;
    }

    inline void bump(const uint8_t* data, uint64_t hash, size_t offset, size_t wlen) {
        if ((len + 1) * 10 > entries.size() * 7) {
            grow();
        }
        size_t idx = static_cast<size_t>(hash) & mask;
        for (;;) {
            Entry& cur = entries[idx];
            if (cur.count == 0) {
                cur = {hash, static_cast<uint32_t>(offset), static_cast<uint32_t>(wlen), 1};
                ++len;
                return;
            }
            if (cur.hash == hash && cur.len == wlen &&
                eq_ignore_ascii_case(data, cur.offset, offset, wlen)) {
                ++cur.count;
                return;
            }
            idx = (idx + 1) & mask;
        }
    }
};

static void process_corpus(const std::vector<uint8_t>& corpus,
                           uint64_t& out_tokens, size_t& out_unique, uint64_t& out_check) {
    WordTable table(8192);
    uint64_t total_tokens = 0;
    const uint8_t* data = corpus.data();
    size_t n = corpus.size();
    size_t i = 0;

    while (i < n) {
        while (i < n && !is_ascii_alpha(data[i])) ++i;
        if (i >= n) break;
        size_t start = i;
        uint64_t h = 0xcbf29ce484222325ULL;
        while (i < n && is_ascii_alpha(data[i])) {
            h ^= static_cast<uint64_t>(ascii_lower(data[i]));
            h *= 0x100000001b3ULL;
            ++i;
        }
        table.bump(data, h, start, i - start);
        ++total_tokens;
    }

    Entry top[10] = {};
    size_t top_len = 0;
    for (size_t idx = 0; idx < table.entries.size(); ++idx) {
        Entry e = table.entries[idx];
        if (e.count == 0) continue;
        if (top_len == 10) {
            Entry last = top[9];
            if (e.count < last.count ||
                (e.count == last.count && lex_cmp_ignore_case(data, e, last) >= 0)) {
                continue;
            }
        }
        size_t pos = (top_len < 10) ? top_len++ : 9;
        top[pos] = e;
        while (pos > 0) {
            Entry prev = top[pos - 1];
            bool better = top[pos].count > prev.count ||
                          (top[pos].count == prev.count && lex_cmp_ignore_case(data, top[pos], prev) < 0);
            if (better) {
                top[pos - 1] = top[pos];
                top[pos] = prev;
                --pos;
            } else {
                break;
            }
        }
    }

    uint64_t check = 0xcbf29ce484222325ULL;
    check ^= total_tokens;
    check *= 0x100000001b3ULL;
    check ^= static_cast<uint64_t>(table.len);
    check *= 0x100000001b3ULL;
    for (size_t k = 0; k < top_len; ++k) {
        check ^= top[k].hash;
        check *= 0x100000001b3ULL;
        check ^= top[k].count;
        check *= 0x100000001b3ULL;
    }

    out_tokens = total_tokens;
    out_unique = table.len;
    out_check = check;
}

int main() {
    auto corpus = generate_corpus();

    uint64_t total_tokens = 0, checksum = 0;
    size_t unique_words = 0;
    auto t0 = std::chrono::steady_clock::now();
    process_corpus(corpus, total_tokens, unique_words, checksum);
    auto t1 = std::chrono::steady_clock::now();
    uint64_t elapsed_ns = static_cast<uint64_t>(
        std::chrono::duration_cast<std::chrono::nanoseconds>(t1 - t0).count());

    double mb_per_sec = static_cast<double>(corpus.size()) * 1000.0 / static_cast<double>(elapsed_ns);
    std::printf("WORKLOAD=05_textproc\n");
    std::printf("TIME_NS=%llu\n", static_cast<unsigned long long>(elapsed_ns));
    std::printf("THROUGHPUT=%.6f\n", mb_per_sec);
    std::printf("THROUGHPUT_UNIT=MB/s\n");
    std::printf("CORPUS_BYTES=%zu\n", corpus.size());
    std::printf("TOTAL_TOKENS=%llu\n", static_cast<unsigned long long>(total_tokens));
    std::printf("UNIQUE_WORDS=%zu\n", unique_words);
    std::printf("CHECKSUM=%016llx:%llu:%zu\n",
                static_cast<unsigned long long>(checksum),
                static_cast<unsigned long long>(total_tokens),
                unique_words);
    return 0;
}
