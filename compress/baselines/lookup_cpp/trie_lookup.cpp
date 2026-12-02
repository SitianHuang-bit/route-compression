// trie_lookup.cpp - plain unibit binary trie LPM, lookup-speed baseline.
//
// This is the uncompressed reference for the lookup-speed experiments,
// benchmarked under the same protocol as hbs_lookup.cpp: build the structure
// from a FIB file, warm up, then time several rounds of random lookups and
// report throughput as JSON. A running checksum of the returned ports is
// folded in so the compiler cannot optimize the lookups away.
//

#include <bits/stdc++.h>
using namespace std;
typedef long long i64;

static inline uint32_t mask32(int l) { return l ? (0xFFFFFFFFu << (32 - l)) : 0u; }

struct Trie {
    vector<array<int32_t, 2>> ch;
    vector<i64> port;                     // next hop on prefix nodes, -1 elsewhere
    Trie() { ch.push_back({-1, -1}); port.push_back(-1); }
    void insert(uint32_t v, int plen, i64 c) {
        int u = 0;
        for (int i = 0; i < plen; i++) {
            int b = (v >> (31 - i)) & 1;
            int nx = ch[u][b];
            if (nx == -1) {
                nx = (int)ch.size();
                ch.push_back({-1, -1});
                port.push_back(-1);
                ch[u][b] = nx;
            }
            u = nx;
        }
        port[u] = c;
    }
    inline i64 lookup(uint32_t ip) const {
        int u = 0;
        i64 best = port[0];
        for (int i = 0; i < 32; i++) {
            int b = (ip >> (31 - i)) & 1;
            u = ch[u][b];
            if (u == -1) break;
            if (port[u] != -1) best = port[u];
        }
        return best;
    }
};

// xorshift64* PRNG for reproducible query streams
struct Rng {
    uint64_t s;
    explicit Rng(uint64_t seed) : s(seed ? seed : 0x9E3779B97F4A7C15ULL) {}
    inline uint32_t next() {
        s ^= s >> 12; s ^= s << 25; s ^= s >> 27;
        return (uint32_t)((s * 0x2545F4914F6CDD1DULL) >> 32);
    }
};

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: trie_lookup <fib.txt> [nqueries] [rounds]\n");
        return 1;
    }
    long long nq = (argc >= 3) ? atoll(argv[2]) : 10000000LL;
    int rounds = (argc >= 4) ? atoi(argv[3]) : 7;

    ifstream in(argv[1]);
    string ps; i64 c;
    Trie t;
    long long nr = 0;
    while (in >> ps >> c) {
        auto slash = ps.find('/');
        if (slash == string::npos) continue;
        int l = stoi(ps.substr(slash + 1));
        unsigned o[4];
        if (sscanf(ps.c_str(), "%u.%u.%u.%u", &o[0], &o[1], &o[2], &o[3]) != 4) continue;
        uint32_t v = ((o[0] << 24) | (o[1] << 16) | (o[2] << 8) | o[3]) & mask32(l);
        t.insert(v, l, c);
        nr++;
    }
    fprintf(stderr, "trie: %lld rules, %zu nodes (%.2f MB at 16 B/node)\n",
            nr, t.ch.size(), t.ch.size() * 16.0 / 1048576.0);

    // Pre-generate the query stream once so generation cost is never timed.
    vector<uint32_t> queries(nq);
    Rng rng(42);
    for (long long i = 0; i < nq; i++) queries[i] = rng.next();

    // Warm-up round (untimed)
    uint64_t checksum = 0;
    for (long long i = 0; i < nq; i++) checksum += (uint64_t)t.lookup(queries[i]);

    vector<double> mlps;
    for (int r = 0; r < rounds; r++) {
        auto t0 = chrono::steady_clock::now();
        uint64_t acc = 0;
        for (long long i = 0; i < nq; i++) acc += (uint64_t)t.lookup(queries[i]);
        auto t1 = chrono::steady_clock::now();
        double sec = chrono::duration<double>(t1 - t0).count();
        mlps.push_back(nq / sec / 1e6);
        checksum ^= acc;
    }
    sort(mlps.begin(), mlps.end());
    printf("{\"scheme\":\"unibit_trie\",\"rules\":%lld,\"nodes\":%zu,"
           "\"queries\":%lld,\"rounds\":%d,\"best_mlps\":%.3f,"
           "\"median_mlps\":%.3f,\"checksum\":%llu}\n",
           nr, t.ch.size(), nq, rounds, mlps.back(), mlps[rounds / 2],
           (unsigned long long)checksum);
    return 0;
}
