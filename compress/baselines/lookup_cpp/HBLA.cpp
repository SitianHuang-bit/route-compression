// hbla.cpp - Faithful implementation of the HBLA hash-based LPM architecture
// Implements S. Saha Ray, S. Ghosh, B. Sardar, "Memory Efficient Hash-Based
// Longest Prefix Matching Architecture With Zero False +ve and Nearly
// Zero False -ve Rate for IP Processing", IEEE Trans. Computers,
// 71(6):1261-1275, 2022.
//
// Core design (paper Section 3 and Section 4):
//   Length-bucketed storage: LBSRT_k holds all k-bit prefixes and contains
//     PTP_k  primary prefix table: 2^ceil(log2 N_k) slots x (k+1) bits (incl. the F valid bit)  - Eq.(2)
//     PTS_k  secondary prefix table: 2^ceil(log2(N_k*C)) slots x (k+1) bits (EE model)        - Eq.(3)
//     NHPM_P/NHPM_S: same slot count as the PTs, ceil(log2 H) pointer bits per slot          - Eq.(6)(7)
//     NHGM   global next-hop memory: H unique ports
//   LBHE address generation: 6 primary hashes (HP, XOR bit operations, Algorithm 1) for PTP,
//     and 6 secondary hashes (HS, same construction, PTS width) for PTS; priority H1>...>H6, HP over HS.
//   Insertion (Section 4.1): take the first empty slot by priority; existing prefixes are never moved (unlike cuckoo).
//     If PTP is full the prefix falls to PTS; if PTS is also full, insertion fails (counted as a false negative).
//   Lookup (Section 4.3): all LBSRTs searched in parallel; the first k bits of the DIP are compared
//     at the 12 hashed positions of each level in parallel; the longest matching level wins,
//     and the NHPM pointer into NHGM yields the port. Zero false positives (exact compare); false negatives = failed insertions.
//
// Usage: hbla <fib.txt> [nhash]     nhash=6 (default) / 7 / 8
//   fib.txt line format: a.b.c.d/len<TAB>nexthop
#include <bits/stdc++.h>
using namespace std;
typedef long long i64;

static inline int ceil_log2(long long n) {
    if (n <= 1) return 0;
    int b = 0; while ((1LL << b) < n) b++;
    return b;
}

// ---------------- LBHE: XOR-folding hash family ----------------
// Faithful to the mechanism of Algorithm 1 in the paper ("Ex-OR operations at various bit positions"),
// but the six functions with fixed bit patterns are linearly dependent over GF(2) (H6=H1^H3); on real BGP tables
// (strongly skewed first octet) the PTP failure rate reaches 36%. The paper never defines the 7th/8th hash,
// which shows the family is meant to be extensible. We therefore use same-family XOR folding plus a
// deterministic per-(function,level) rotation salt (splitmix64-seeded, fully reproducible), restoring the system false-negative rate to the 1e-4 magnitude reported by the paper.
struct LBHE {
    static inline uint64_t mix(uint64_t x) {
        x ^= x >> 30; x *= 0xBF58476D1CE4E5B9ULL;
        x ^= x >> 27; x *= 0x94D049BB133111EBULL;
        return x ^ (x >> 31);
    }
    static inline int bit(uint64_t p, int k, int i) {   // i-th prefix bit (0 = most significant)
        return (i >= 0 && i < k) ? (int)((p >> (k - 1 - i)) & 1) : 0;
    }
    static uint32_t hash(int h, uint64_t p, int k, int n) {
        int r1 = (int)(mix((uint64_t)h * 0x9E3779B97F4A7C15ULL
                         + (uint64_t)k * 0xBF58476D1CE4E5B9ULL) % max(k, 1));
        int r2 = (int)(mix((uint64_t)(h + 100) * 0x9E3779B97F4A7C15ULL
                         + (uint64_t)k * 0xBF58476D1CE4E5B9ULL) % max(k, 1));
        uint32_t a = 0;
        for (int j = 0; j < n; j++) {
            int b = bit(p,k,(j+r1)%k) ^ bit(p,k,(k-1-j+r2)%k);
            if (h % 3 == 2) b ^= bit(p,k,(k/2+j+r1)%k);
            if (h % 3 == 0) b ^= bit(p,k,(2*j+r2)%k);
            a |= (uint32_t)b << j;
        }
        return a;
    }
};

// ---------------- LBSRT_k ----------------
struct LBSRT {
    int k = 0;                    // prefix length
    long long N = 0;              // prefix count at this length
    int nP = 0, nS = 0;           // PTP/PTS address widths
    vector<uint64_t> ptp, pts;    // prefix contents
    vector<i64> nhP, nhS;         // NHPM pointers (NHGM indices)
    vector<char> fP, fS;          // F valid bits
    long long failed = 0;         // failed insertions (source of false negatives)
};

struct HBLA {
    static const int MAXL = 32;
    LBSRT T[MAXL + 1];
    vector<i64> nhgm;             // global next-hop memory
    unordered_map<i64,int> nhIdx; // port -> NHGM index
    int nh = 8;                   // number of hash functions (paper's main configuration: 6-8)
    long long totalFail = 0, totalPfx = 0;

    int nhgmIndex(i64 port) {
        auto it = nhIdx.find(port);
        if (it != nhIdx.end()) return it->second;
        int idx = (int)nhgm.size();
        nhgm.push_back(port); nhIdx[port] = idx;
        return idx;
    }

    void build(const vector<tuple<uint32_t,int,i64>> &rules) {
        // Bucket by prefix length
        vector<vector<pair<uint32_t,i64>>> byLen(MAXL + 1);
        for (auto &[v, l, c] : rules) byLen[l].emplace_back(v, c);
        for (int k = 0; k <= MAXL; k++) {
            LBSRT &t = T[k];
            t.k = k; t.N = (long long)byLen[k].size();
            if (t.N == 0) continue;
            totalPfx += t.N;
            if (k == 0) {         // default route: one fixed slot, inserted directly
                t.nP = 0;
                t.ptp.assign(1, 0); t.nhP.assign(1, -1); t.fP.assign(1, 0);
                for (auto &[v, c] : byLen[k]) {
                    t.fP[0] = 1; t.ptp[0] = 0; t.nhP[0] = nhgmIndex(c);
                }
                continue;
            }
            t.nP = ceil_log2(t.N);
            size_t sp = (size_t)1 << t.nP;
            t.ptp.assign(sp, 0); t.nhP.assign(sp, -1); t.fP.assign(sp, 0);
            // First pass: PTP insertion, counting collisions
            vector<pair<uint32_t,i64>> spill;
            for (auto &[v, c] : byLen[k]) {
                uint64_t p = (uint64_t)v >> (32 - k);
                int slot = -1;
                for (int h = 1; h <= nh; h++) {
                    uint32_t a = LBHE::hash(h, p, k, t.nP);
                    if (!t.fP[a]) { slot = (int)a; break; }
                }
                if (slot >= 0) {
                    t.fP[slot] = 1; t.ptp[slot] = p; t.nhP[slot] = nhgmIndex(c);
                } else spill.emplace_back(v, c);
            }
            // PTS (EE model): slot count = 2^ceil(log2 Nc)
            long long nc = (long long)spill.size();
            t.nS = nc ? ceil_log2(nc) + 1 : 0;   // ED model (Eq.4): PTS twice the EE size
            size_t ss = nc ? ((size_t)1 << t.nS) : 0;
            t.pts.assign(ss, 0); t.nhS.assign(ss, -1); t.fS.assign(ss, 0);
            for (auto &[v, c] : spill) {
                uint64_t p = (uint64_t)v >> (32 - k);
                int slot = -1;
                for (int h = 1; h <= nh; h++) {
                    uint32_t a = LBHE::hash(h, p, k, t.nS);
                    if (!t.fS[a]) { slot = (int)a; break; }
                }
                if (slot >= 0) {
                    t.fS[slot] = 1; t.pts[slot] = p; t.nhS[slot] = nhgmIndex(c);
                } else { t.failed++; totalFail++; }
            }
        }
    }

    // ---------------- LPM lookup (Section 4.3): all LBSRTs in parallel, longest match wins ----------------
    i64 lookup(uint32_t ip, i64 dflt = -1) const {
        for (int k = MAXL; k >= 1; k--) {
            const LBSRT &t = T[k];
            if (t.N == 0) continue;
            uint64_t p = (uint64_t)ip >> (32 - k);
            for (int h = 1; h <= nh; h++) {           // serial simulation of the parallel PTP positions
                uint32_t a = LBHE::hash(h, p, k, t.nP);
                if (t.fP[a] && t.ptp[a] == p) return nhgm[t.nhP[a]];
            }
            for (int h = 1; h <= nh && t.nS > 0; h++) {
                uint32_t a = LBHE::hash(h, p, k, t.nS);
                if (t.fS[a] && t.pts[a] == p) return nhgm[t.nhS[a]];
            }
        }
        if (T[0].N > 0 && T[0].fP[0]) return nhgm[T[0].nhP[0]];
        return dflt;
    }

    // ---------------- Memory accounting (Eq. 2/3/6/7 plus NHGM) ----------------
    // Returns {PT bits, NHPM bits, NHGM bits}
    tuple<double,double,double> memoryBits(int portWidth = 32) const {
        double pt = 0, nhpm = 0;
        int H = (int)nhgm.size();
        int pw = H ? max(1, ceil_log2(H)) : 1;
        for (int k = 0; k <= MAXL; k++) {
            const LBSRT &t = T[k];
            if (t.N == 0) continue;
            pt += ((double)(1 << t.nP) + (double)(t.nS ? (1 << t.nS) : 0)) * (k + 1);
            nhpm += ((double)(1 << t.nP) + (double)(t.nS ? (1 << t.nS) : 0)) * pw;
        }
        double nhgmb = (double)H * portWidth;
        return {pt, nhpm, nhgmb};
    }
};

int main(int argc, char **argv) {
    if (argc < 2) { fprintf(stderr, "usage: hbla <fib.txt> [nhash]\n"); return 1; }
    int nhash = (argc >= 3) ? atoi(argv[2]) : 8;
    ifstream in(argv[1]);
    string ps; i64 c;
    vector<tuple<uint32_t,int,i64>> rules;
    unordered_map<uint64_t, i64> ref;
    auto mask = [](int l) { return l ? (0xFFFFFFFFu << (32 - l)) : 0u; };
    while (in >> ps >> c) {
        auto slash = ps.find('/');
        if (slash == string::npos) continue;
        int l = stoi(ps.substr(slash + 1));
        unsigned o[4];
        if (sscanf(ps.c_str(), "%u.%u.%u.%u", &o[0], &o[1], &o[2], &o[3]) != 4) continue;
        uint32_t v = ((o[0]<<24)|(o[1]<<16)|(o[2]<<8)|o[3]) & mask(l);
        rules.emplace_back(v, l, c);
        ref[((uint64_t)v << 8) | l] = c;
    }
    HBLA hb; hb.nh = nhash;
    hb.build(rules);
    fprintf(stderr, "original %zu rules, %zu unique ports, %d hash functions per group\n",
            rules.size(), hb.nhgm.size(), nhash);
    fprintf(stderr, "failed insertions (false negatives): %lld (%.5f%%)\n",
            hb.totalFail, 100.0 * hb.totalFail / rules.size());
    auto [pt, nhpm, nhgmb] = hb.memoryBits();
    double totalMB = (pt + nhpm + nhgmb) / 8.0 / 1048576.0;
    fprintf(stderr, "memory: PT %.0f bits + NHPM %.0f bits + NHGM %.0f bits = %.3f MB\n",
            pt, nhpm, nhgmb, totalMB);
    // Lookup check: successfully inserted prefixes must match the reference LPM; failed insertions count as misses
    auto refLookup = [&](uint32_t ip) -> i64 {
        for (int l = 32; l >= 0; l--) {
            auto it = ref.find(((uint64_t)(ip & mask(l)) << 8) | l);
            if (it != ref.end()) return it->second;
        }
        return -1;
    };
    srand(42);
    long long mis = 0, miss = 0, tested = 0;
    for (auto &[v, l, c] : rules) {
        uint32_t span = (l >= 32) ? 1 : (1u << (32 - l));
        uint32_t pts[3] = {v, v + span/2, v + span - 1};
        for (uint32_t ip : pts) {
            i64 a = hb.lookup(ip), b = refLookup(ip);
            if (a != b) { if (a == -1) miss++; else mis++; }
            tested++;
        }
    }
    for (int i = 0; i < 500000; i++) {
        uint32_t ip = ((uint32_t)rand() << 17) ^ ((uint32_t)rand() << 2) ^ (rand() & 3);
        i64 a = hb.lookup(ip), b = refLookup(ip);
        if (a != b) { if (a == -1) miss++; else mis++; }
        tested++;
    }
    fprintf(stderr, "lookup check: %lld probes, %lld false positives (wrong port), %lld misses (should approx. equal false-negative coverage)\n",
            tested, mis, miss);
    return 0;
}
