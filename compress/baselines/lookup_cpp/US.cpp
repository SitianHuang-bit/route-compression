// us.cpp - Faithful implementation of the US (Unite and Split) FIB compression algorithm
// Implements Y. Zhang et al., "Compressing IP Forwarding Tables with Small
// Bounded Update Time", Computer Networks, 106:77-90, 2016.
//
// Core design (paper Section 2.4 and Section 3):
//   Each trie node maintains oldport (next hop before compression) and leftport/rightport (the two next hops after compression).
//   The first post-order pass performs unite: when at least two nodes of the triple {q, q1, q2} are free and carry a port,
//   the children's ports are absorbed into the parent (q.leftport = port of q1 or q, q.rightport = port of q2 or q).
//   Each node joins at most one unite, and changes are confined to two adjacent levels.
//   The second post-order pass performs split: a node with a single port replicates h as h|h.
//   The data-plane FIB is the union of united and split nodes; lookup is LPM over this set,
//   and bit n+1 of the IP selects leftport (bit 0) or rightport (bit 1) for a matched length-n prefix.
//   Updates (Section 3.1): four announce cases and three withdraw cases, at most 3 nodes touched per update.
//
// Usage:
//   us compress <fib.txt> [out.txt]     full compression; prints the rule count, optionally writes the rule file, and runs a full LPM equivalence check
//   us update   <fib.txt> <updates.txt> incremental-update demo with verification
// fib.txt line format:     a.b.c.d/len<TAB>nexthop
// updates.txt line format: a|w<TAB>a.b.c.d/len<TAB>nexthop   (a=announce, w=withdraw)
#include <bits/stdc++.h>
using namespace std;
typedef long long i64;
const i64 NONE = -1;          // no port

// ---------------- Trie (control plane, full oldport information) ----------------
struct US {
    vector<int> ch0, ch1, par;
    vector<i64> oldport, leftport, rightport;
    vector<uint32_t> addr;
    vector<uint8_t> dep;
    // Node type: 0=free, 1=united (emitted), 2=participator (absorbed, not emitted), 3=split (emitted)
    vector<uint8_t> type;
    int nChanged = 0;         // nodes touched by a single update (paper bound: 3)

    US() { newNode(-1, 0, 0); }
    int newNode(int p, int d, uint32_t a) {
        ch0.push_back(-1); ch1.push_back(-1); par.push_back(p);
        oldport.push_back(NONE); leftport.push_back(NONE); rightport.push_back(NONE);
        addr.push_back(a); dep.push_back((uint8_t)d); type.push_back(0);
        return (int)oldport.size() - 1;
    }
    int walk(uint32_t v, int plen, bool create) {
        int u = 0;
        for (int i = 0; i < plen; i++) {
            int b = (v >> (31 - i)) & 1;
            int nx = b ? ch1[u] : ch0[u];
            if (nx == -1) {
                if (!create) return -1;
                nx = newNode(u, i + 1, v & (0xFFFFFFFFu << (32 - i - 1)));
                if (b) ch1[u] = nx; else ch0[u] = nx;
            }
            u = nx;
        }
        return u;
    }

    // ---------------- Initial compression: two post-order passes (Section 2.4) ----------------
    // Post-order = reverse index order (a parent index is always smaller than its children)
    void compress() {
        int n = (int)oldport.size();
        // First pass: unite (four models: at least two of {q,q1,q2} are free and carry a port)
        for (int u = n - 1; u >= 0; u--) {
            int c0 = ch0[u], c1 = ch1[u];
            bool fu = (type[u] == 0 && oldport[u] != NONE);
            bool f0 = (c0 != -1 && type[c0] == 0 && oldport[c0] != NONE);
            bool f1 = (c1 != -1 && type[c1] == 0 && oldport[c1] != NONE);
            if ((int)fu + (int)f0 + (int)f1 >= 2) {
                // "1" is the next hop of q1 (or q), "2" is the next hop of q2 (or q)
                leftport[u]  = f0 ? oldport[c0] : oldport[u];
                rightport[u] = f1 ? oldport[c1] : oldport[u];
                type[u] = 1;                       // united
                if (f0) type[c0] = 2;              // participator
                if (f1) type[c1] = 2;
            }
        }
        // Second pass: split (Algorithm 2: a prefix node with exactly one port, h -> h|h)
        for (int u = n - 1; u >= 0; u--)
            if (type[u] == 0 && oldport[u] != NONE) {
                leftport[u] = rightport[u] = oldport[u];
                type[u] = 3;
            }
    }

    // ---------------- Data-plane rule set = united + split ----------------
    vector<tuple<uint32_t,int,i64,i64>> rules() const {
        vector<tuple<uint32_t,int,i64,i64>> out;
        for (int u = 0; u < (int)oldport.size(); u++)
            if (type[u] == 1 || type[u] == 3)
                out.emplace_back(addr[u], (int)dep[u], leftport[u], rightport[u]);
        sort(out.begin(), out.end());
        return out;
    }

    // ---------------- Lookup (Section 3.3): LPM over the emitted set plus bit n+1 ----------------
    i64 lookup(uint32_t ip) const {
        int u = 0, best = -1;
        if (type[0] == 1 || type[0] == 3) best = 0;
        for (int i = 0; i < 32; i++) {
            int b = (ip >> (31 - i)) & 1;
            u = b ? ch1[u] : ch0[u];
            if (u == -1) break;
            if (type[u] == 1 || type[u] == 3) best = u;
        }
        if (best == -1) return NONE;
        int b = (dep[best] >= 32) ? 0 : ((ip >> (31 - dep[best])) & 1);
        return b ? rightport[best] : leftport[best];
    }

    // ---------------- Incremental update (Section 3.1): four announce cases ----------------
    void announce(uint32_t v, int plen, i64 h) {
        nChanged = 0;
        int u = walk(v, plen, true);
        oldport[u] = h; touch(u);
        if (type[u] == 1) {                        // Case I: united
            int c0 = ch0[u], c1 = ch1[u];
            bool p0 = (c0 != -1 && type[c0] == 2), p1 = (c1 != -1 && type[c1] == 2);
            if (p0 && p1) { /* both ports unchanged */ }
            else if (p0) { rightport[u] = h; }
            else if (p1) { leftport[u] = h; }
            else { leftport[u] = rightport[u] = h; }  // neither child is a participator (defensive)
        } else if (type[u] == 2) {                 // Case II: participator
            int p = par[u];
            if (ch0[p] == u) leftport[p] = h; else rightport[p] = h;
            touch(p);
        } else if (type[u] == 3) {                 // Case III: split
            leftport[u] = rightport[u] = h;
        } else {                                   // Case IV: empty/new node
            int p = par[u];
            bool canUnite = false;
            // A child may join unite if it is free with a port (type 0) or a split node (type 3, Fig.4 example 4)
            auto canJoin = [&](int x) {
                return x != -1 && ((type[x] == 0 && oldport[x] != NONE) || type[x] == 3);
            };
            if (p != -1 && type[p] == 0) {         // the parent must be free (not united/participator)
                int sib = (ch0[p] == u) ? ch1[p] : ch0[p];
                bool parHas = (oldport[p] != NONE);
                canUnite = canJoin(sib) || parHas; // u already has a port; one more carrier enables unite
                if (canUnite) {
                    int c0 = ch0[p], c1 = ch1[p];
                    bool f0 = canJoin(c0), f1 = canJoin(c1);
                    leftport[p]  = f0 ? oldport[c0] : oldport[p];
                    rightport[p] = f1 ? oldport[c1] : oldport[p];
                    type[p] = 1; touch(p);
                    if (f0 && c0 != u) type[c0] = 2;
                    if (f1 && c1 != u) type[c1] = 2;
                }
            }
            if (!canUnite) {                       // otherwise split itself
                leftport[u] = rightport[u] = h;
                type[u] = 3;
            }
        }
    }

    // ---------------- Incremental update (Section 3.1): three withdraw cases ----------------
    void withdraw(uint32_t v, int plen) {
        nChanged = 0;
        int u = walk(v, plen, false);
        if (u == -1 || oldport[u] == NONE) return;
        oldport[u] = NONE; touch(u);
        if (type[u] == 1) {                        // Case I: united
            int c0 = ch0[u], c1 = ch1[u];
            bool p0 = (c0 != -1 && type[c0] == 2), p1 = (c1 != -1 && type[c1] == 2);
            if (p0 && p1) { /* still united; both ports unchanged */ }
            else {
                // the sole participator child is detached (split); u becomes empty
                int c = p0 ? c0 : c1;
                leftport[c] = rightport[c] = oldport[c];
                type[c] = 3; touch(c);
                leftport[u] = rightport[u] = NONE; type[u] = 0;
            }
        } else if (type[u] == 2) {                 // Case II: participator
            int p = par[u];
            int sib = (ch0[p] == u) ? ch1[p] : ch0[p];
            bool sibPart = (sib != -1 && type[sib] == 2);
            type[u] = 0; leftport[u] = rightport[u] = NONE;
            if (sibPart) {
                if (oldport[p] != NONE) {          // the sibling stays united into p; u's side falls back to p
                    if (ch0[p] == u) leftport[p] = oldport[p];   // Fig.4 example 2: D.leftport = D.oldport
                    else             rightport[p] = oldport[p];
                } else {                           // the sibling splits; p becomes empty
                    leftport[sib] = rightport[sib] = oldport[sib];
                    type[sib] = 3; touch(sib);
                    leftport[p] = rightport[p] = NONE; type[p] = 0;
                }
            } else {                               // the parent splits
                leftport[p] = rightport[p] = oldport[p];
                type[p] = 3;
            }
            touch(p);
        } else {                                   // Case III: split node
            leftport[u] = rightport[u] = NONE; type[u] = 0;
        }
    }
    void touch(int) { nChanged++; }
};

// ---------------- Reference LPM (plain FIB dictionary) ----------------
struct RefLpm {
    unordered_map<uint64_t, i64> D;   // (addr|plen) -> port
    static uint32_t mask(int l) { return l ? (0xFFFFFFFFu << (32 - l)) : 0; }
    void set(uint32_t v, int l, i64 c) { D[((uint64_t)(v & mask(l)) << 8) | l] = c; }
    void del(uint32_t v, int l) { D.erase(((uint64_t)(v & mask(l)) << 8) | l); }
    i64 lookup(uint32_t ip) const {
        for (int l = 32; l >= 0; l--) {
            auto it = D.find(((uint64_t)(ip & mask(l)) << 8) | l);
            if (it != D.end()) return it->second;
        }
        return NONE;
    }
};

static inline bool parsePrefix(const string &s, uint32_t &v, int &plen) {
    auto slash = s.find('/');
    if (slash == string::npos) return false;
    plen = stoi(s.substr(slash + 1));
    unsigned o[4];
    if (sscanf(s.c_str(), "%u.%u.%u.%u", &o[0], &o[1], &o[2], &o[3]) != 4) return false;
    v = (o[0] << 24) | (o[1] << 16) | (o[2] << 8) | o[3];
    v &= RefLpm::mask(plen);
    return true;
}

int main(int argc, char **argv) {
    if (argc >= 3 && string(argv[1]) == "compress") {
        ifstream in(argv[2]);
        string ps; i64 c;
        US us; RefLpm ref;
        vector<tuple<uint32_t,int,i64>> orig;
        while (in >> ps >> c) {
            uint32_t v; int l;
            if (!parsePrefix(ps, v, l)) continue;
            us.walk(v, l, true);
            int u = us.walk(v, l, false);
            us.oldport[u] = c;
            ref.set(v, l, c);
            orig.emplace_back(v, l, c);
        }
        fprintf(stderr, "original %zu rules, trie %zu nodes\n", orig.size(), us.oldport.size());
        us.compress();
        auto out = us.rules();
        fprintf(stderr, "US compressed: %zu rules (%.2f%%)\n",
                out.size(), 100.0 * out.size() / orig.size());
        if (argc >= 4) {
            ofstream o(argv[3]);
            for (auto &[v, l, lp, rp] : out)
                o << ((v>>24)&255) << '.' << ((v>>16)&255) << '.' << ((v>>8)&255)
                  << '.' << (v&255) << '/' << l << '\t' << lp << '\t' << rp << '\n';
        }
        // Semantic check: 3 addresses per original rule plus 500k random lookups
        srand(42);
        long long mis = 0, tested = 0;
        for (auto &[v, l, c] : orig) {
            uint32_t span = (l >= 32) ? 1 : (1u << (32 - l));
            uint32_t pts[3] = {v, v + span/2, v + span - 1};
            for (uint32_t ip : pts) {
                if (us.lookup(ip) != ref.lookup(ip)) mis++;
                tested++;
            }
        }
        for (int i = 0; i < 500000; i++) {
            uint32_t ip = ((uint32_t)rand() << 17) ^ ((uint32_t)rand() << 2) ^ (rand() & 3);
            if (us.lookup(ip) != ref.lookup(ip)) mis++;
            tested++;
        }
        fprintf(stderr, "equivalence check: %lld probes, %lld mismatches\n", tested, mis);
        return 0;
    }
    if (argc >= 4 && string(argv[1]) == "update") {
        ifstream in(argv[2]);
        string ps; i64 c;
        US us; RefLpm ref;
        while (in >> ps >> c) {
            uint32_t v; int l;
            if (!parsePrefix(ps, v, l)) continue;
            int u = us.walk(v, l, true);
            us.oldport[u] = c; ref.set(v, l, c);
        }
        us.compress();
        auto out0 = us.rules();
        // Event stream: a/w prefix [port]
        ifstream ev(argv[3]);
        string op; long long m = 0, maxChanged = 0, sumChanged = 0;
        while (ev >> op >> ps) {
            uint32_t v; int l;
            if (!parsePrefix(ps, v, l)) continue;
            if (op == "a") { ev >> c; us.announce(v, l, c); ref.set(v, l, c); }
            else { us.withdraw(v, l); ref.del(v, l); }
            maxChanged = max(maxChanged, (long long)us.nChanged);
            sumChanged += us.nChanged; m++;
        }
        fprintf(stderr, "%lld updates: avg %.2f nodes touched, max %lld (paper bound 3)\n",
                m, m ? (double)sumChanged / m : 0.0, maxChanged);
        fprintf(stderr, "rule-count drift: initial %zu -> now %zu\n", out0.size(), us.rules().size());
        srand(7);
        long long mis = 0;
        for (int i = 0; i < 500000; i++) {
            uint32_t ip = ((uint32_t)rand() << 17) ^ ((uint32_t)rand() << 2) ^ (rand() & 3);
            if (us.lookup(ip) != ref.lookup(ip)) mis++;
        }
        fprintf(stderr, "post-update 500k random-flow check: %lld mismatches\n", mis);
        return 0;
    }
    fprintf(stderr, "usage: us compress <fib> [out] | us update <fib> <updates>\n");
    return 1;
}
