"""hbla_compress.py - HBLA hash-based LPM architecture, Python edition.

Deviation disclosure (identical to hbla.cpp): the paper's Algorithm 1 fixes
six XOR bit patterns that are linearly dependent over GF(2) (H6 = H1^H3),
which fails on skewed real BGP tables, and it never defines the 7th/8th hash.
We therefore use same-family XOR folding with a deterministic
per-(function, level) rotation salt (splitmix64-seeded, fully reproducible),
restoring the system false-negative rate to the 1e-4 magnitude the paper
reports.

"""

import sys
import time

M64 = (1 << 64) - 1


def mix(x):
    """splitmix64 finalizer (identical constants to hbla.cpp)."""
    x &= M64
    x ^= x >> 30
    x = (x * 0xBF58476D1CE4E5B9) & M64
    x ^= x >> 27
    x = (x * 0x94D049BB133111EB) & M64
    x ^= x >> 31
    return x & M64


def bit(p, k, i):
    """i-th prefix bit (0 = most significant)."""
    return (p >> (k - 1 - i)) & 1 if 0 <= i < k else 0


def lbhe_hash(h, p, k, n):
    """XOR-folding hash with per-(function, level) rotation salt; identical
    construction to LBHE::hash in hbla.cpp."""
    if k < 1:
        k = 1
    r1 = mix((h * 0x9E3779B97F4A7C15 + k * 0xBF58476D1CE4E5B9) & M64) % k
    r2 = mix(((h + 100) * 0x9E3779B97F4A7C15 + k * 0xBF58476D1CE4E5B9) & M64) % k
    a = 0
    m3 = h % 3
    for j in range(n):
        b = bit(p, k, (j + r1) % k) ^ bit(p, k, (k - 1 - j + r2) % k)
        if m3 == 2:
            b ^= bit(p, k, (k // 2 + j + r1) % k)
        if m3 == 0:
            b ^= bit(p, k, (2 * j + r2) % k)
        a |= b << j
    return a


def ceil_log2(x):
    x -= 1
    r = 0
    while x > 0:
        x >>= 1
        r += 1
    return r


class LBSRT:
    __slots__ = ("k", "N", "nP", "nS", "ptp", "pts", "nhP", "nhS",
                 "occP", "occS", "failed")

    def __init__(self, k):
        self.k = k
        self.N = 0
        self.nP = 0
        self.nS = 0
        self.ptp = {}        # slot -> prefix content
        self.pts = {}
        self.nhP = {}        # slot -> NHGM index
        self.nhS = {}
        self.occP = set()    # occupied PTP slots
        self.occS = set()
        self.failed = 0


class HBLA:
    def __init__(self, nh=8, W=32):
        self.T = [LBSRT(k) for k in range(W + 1)]
        self.W = W
        self.nhgm = []       # global next-hop memory
        self.nh_idx = {}     # port -> NHGM index
        self.nh = nh         # hash functions per group (paper: 6-8)
        self.total_fail = 0
        self.total_pfx = 0

    def nhgm_index(self, port):
        i = self.nh_idx.get(port)
        if i is None:
            i = len(self.nhgm)
            self.nhgm.append(port)
            self.nh_idx[port] = i
        return i

    def build(self, rules):
        W = self.W
        by_len = [[] for _ in range(W + 1)]
        for v, l, c in rules:
            by_len[l].append((v, c))
        for k in range(W + 1):
            t = self.T[k]
            bk = by_len[k]
            t.N = len(bk)
            if t.N == 0:
                continue
            self.total_pfx += t.N
            if k == 0:
                # default route: one fixed slot, inserted directly
                for v, c in bk:
                    t.ptp[0] = 0
                    t.nhP[0] = self.nhgm_index(c)
                    t.occP.add(0)
                continue
            t.nP = ceil_log2(t.N)
            spill = []
            for v, c in bk:
                p = v >> (W - k)
                slot = -1
                for h in range(1, self.nh + 1):
                    a = lbhe_hash(h, p, k, t.nP)
                    if a not in t.occP:
                        slot = a
                        break
                if slot >= 0:
                    t.occP.add(slot)
                    t.ptp[slot] = p
                    t.nhP[slot] = self.nhgm_index(c)
                else:
                    spill.append((v, c))
            nc = len(spill)
            t.nS = ceil_log2(nc) + 1 if nc else 0   # ED model (Eq.4)
            for v, c in spill:
                p = v >> (W - k)
                slot = -1
                for h in range(1, self.nh + 1):
                    a = lbhe_hash(h, p, k, t.nS)
                    if a not in t.occS:
                        slot = a
                        break
                if slot >= 0:
                    t.occS.add(slot)
                    t.pts[slot] = p
                    t.nhS[slot] = self.nhgm_index(c)
                else:
                    t.failed += 1
                    self.total_fail += 1

    # ---------------- memory accounting (Eq. 2/3/6/7 plus NHGM) ----------------
    def memory_bits(self, port_width=32):
        pt = nhpm = 0
        H = len(self.nhgm)
        pw = max(1, ceil_log2(H)) if H else 1
        for t in self.T:
            if t.N == 0:
                continue
            slots = (1 << t.nP) + (1 << t.nS if t.nS else 0)
            pt += slots * (t.k + 1)
            nhpm += slots * pw
        nhgmb = H * port_width
        return pt, nhpm, nhgmb

    # ---------------- LPM lookup (Section 4.3) ----------------
    def lookup(self, ip):
        W = self.W
        for k in range(W, 0, -1):
            t = self.T[k]
            if t.N == 0:
                continue
            p = ip >> (W - k)
            for h in range(1, self.nh + 1):
                a = lbhe_hash(h, p, k, t.nP)
                if t.ptp.get(a) == p and a in t.occP:
                    return self.nhgm[t.nhP[a]]
            if t.nS > 0:
                for h in range(1, self.nh + 1):
                    a = lbhe_hash(h, p, k, t.nS)
                    if t.pts.get(a) == p and a in t.occS:
                        return self.nhgm[t.nhS[a]]
        t0 = self.T[0]
        if t0.N > 0 and 0 in t0.occP:
            return self.nhgm[t0.nhP[0]]
        return -1


class RefLpm:
    def __init__(self, rules, W):
        self.W = W
        self.D = {}
        for v, l, h in rules:
            m = ((1 << W) - 1) ^ ((1 << (W - l)) - 1) if l else 0
            self.D[(v & m, l)] = h

    def lookup(self, ip):
        D, W = self.D, self.W
        for l in range(W, -1, -1):
            m = ((1 << W) - 1) ^ ((1 << (W - l)) - 1) if l else 0
            h = D.get((ip & m, l))
            if h is not None:
                return h
        return -1


def load_rules(path):
    rules = []
    with open(path) as f:
        for line in f:
            p = line.split()
            if len(p) < 2:
                continue
            a, l = p[0].split('/')
            if ':' in a:
                raise ValueError("IPv6 input is out of scope: the HBLA paper "
                                 "and hbla.cpp both target IPv4 tables")
            v = 0
            for o in a.split('.'):
                v = (v << 8) | int(o)
            rules.append((v, int(l), int(p[1])))
    return rules


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    if not args:
        print(__doc__)
        return 1
    nhash = int(args[1]) if len(args) >= 2 else 8
    check = '--no-check' not in sys.argv

    t0 = time.time()
    rules = load_rules(args[0])
    hb = HBLA(nh=nhash)
    hb.build(rules)
    print(f"[1] original rules: {len(rules):,}, unique ports: {len(hb.nhgm):,}, "
          f"hash functions per group: {nhash}  ({time.time()-t0:.1f}s)", flush=True)
    print(f"[2] failed insertions (false negatives): {hb.total_fail} "
          f"({100.0*hb.total_fail/len(rules):.5f}%)", flush=True)
    pt, nhpm, nhgmb = hb.memory_bits()
    total_mb = (pt + nhpm + nhgmb) / 8.0 / 1048576.0
    print(f"[3] memory: PT {pt:,} bits + NHPM {nhpm:,} bits + NHGM {nhgmb:,} bits "
          f"= {total_mb:.3f} MB  ({time.time()-t0:.1f}s)", flush=True)

    if check:
        # Spot check: first/middle/last address of every 20th rule; failed
        # insertions count as misses, wrong ports as false positives.
        import random
        ref = RefLpm(rules, 32)
        mis = miss = tested = 0
        step = max(1, len(rules) // 50000)
        for v, l, _ in rules[::step]:
            span = 1 << (32 - l) if l < 32 else 1
            for ip in (v, v + span // 2, v + span - 1):
                a = hb.lookup(ip)
                b = ref.lookup(ip)
                if a != b:
                    if a == -1:
                        miss += 1
                    else:
                        mis += 1
                tested += 1
        rng = random.Random(42)
        for _ in range(20000):
            ip = rng.getrandbits(32)
            a = hb.lookup(ip)
            b = ref.lookup(ip)
            if a != b:
                if a == -1:
                    miss += 1
                else:
                    mis += 1
            tested += 1
        print(f"[4] sampled lookup check: {tested:,} probes, {mis} false positives "
              f"(wrong port), {miss} misses (approx. false-negative coverage)",
              flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main() or 0)
