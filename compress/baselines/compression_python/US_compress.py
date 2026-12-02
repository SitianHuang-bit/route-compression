"""us_compress.py - US (Unite and Split) FIB compression, Python edition.

"""

import sys
import time
from array import array

NONE = -1


def load_rules(path):
    rules = []
    with open(path) as f:
        for line in f:
            p = line.split()
            if len(p) < 2:
                continue
            a, l = p[0].split('/')
            if ':' in a:
                raise ValueError("IPv6 input is out of scope: the US paper and "
                                 "us.cpp both target IPv4 forwarding tables")
            v = 0
            for o in a.split('.'):
                v = (v << 8) | int(o)
            l = int(l)
            rules.append((v, l, int(p[1])))
    return rules


class US:
    """Control-plane trie plus the US node state.

    type: 0 = free, 1 = united (emitted), 2 = participator (absorbed, not
    emitted), 3 = split (emitted). Node indices follow creation order, so
    parent < child and reverse index order is a valid post-order.
    """

    def __init__(self, W=32):
        self.W = W
        self.ch = [array('i', [-1]), array('i', [-1])]
        self.oldport = array('q', [NONE])
        self.leftport = array('q', [NONE])
        self.rightport = array('q', [NONE])
        self.dep = array('i', [0])
        self.type = array('b', [0])
        self.addr = [0]

    def new_node(self, d, a):
        self.ch[0].append(-1)
        self.ch[1].append(-1)
        self.oldport.append(NONE)
        self.leftport.append(NONE)
        self.rightport.append(NONE)
        self.dep.append(d)
        self.type.append(0)
        self.addr.append(a)
        return len(self.oldport) - 1

    def insert(self, v, plen, port):
        u, W = 0, self.W
        for i in range(plen):
            b = (v >> (W - 1 - i)) & 1
            nx = self.ch[b][u]
            if nx == -1:
                nx = self.new_node(self.dep[u] + 1,
                                   self.addr[u] | (b << (W - self.dep[u] - 1)))
                self.ch[b][u] = nx
            u = nx
        self.oldport[u] = port
        return u

    # ---------------- initial compression: two post-order passes (Section 2.4)
    def compress(self):
        ch0, ch1 = self.ch[0], self.ch[1]
        old, lp, rp, ty = self.oldport, self.leftport, self.rightport, self.type
        n = len(old)
        # First pass: unite (at least two of {q, q1, q2} are free with a port)
        for u in range(n - 1, -1, -1):
            c0, c1 = ch0[u], ch1[u]
            fu = ty[u] == 0 and old[u] != NONE
            f0 = c0 != -1 and ty[c0] == 0 and old[c0] != NONE
            f1 = c1 != -1 and ty[c1] == 0 and old[c1] != NONE
            if fu + f0 + f1 >= 2:
                # "1" is the next hop of q1 (or q); "2" is the next hop of q2 (or q)
                lp[u] = old[c0] if f0 else old[u]
                rp[u] = old[c1] if f1 else old[u]
                ty[u] = 1                       # united
                if f0:
                    ty[c0] = 2                  # participator
                if f1:
                    ty[c1] = 2
        # Second pass: split (Algorithm 2: a prefix node with exactly one port)
        for u in range(n - 1, -1, -1):
            if ty[u] == 0 and old[u] != NONE:
                lp[u] = rp[u] = old[u]
                ty[u] = 3

    # ---------------- data-plane rule set = united + split ----------------
    def rules(self):
        out = []
        for u in range(len(self.oldport)):
            if self.type[u] == 1 or self.type[u] == 3:
                out.append((self.addr[u], self.dep[u],
                            self.leftport[u], self.rightport[u]))
        out.sort()
        return out

    # ---------------- lookup (Section 3.3): LPM over the emitted set + bit n+1
    def lookup(self, ip):
        u, best = 0, -1
        if self.type[0] == 1 or self.type[0] == 3:
            best = 0
        W = self.W
        for i in range(W):
            b = (ip >> (W - 1 - i)) & 1
            u = self.ch[b][u]
            if u == -1:
                break
            if self.type[u] == 1 or self.type[u] == 3:
                best = u
        if best == -1:
            return NONE
        d = self.dep[best]
        b = 0 if d >= W else (ip >> (W - d)) & 1
        return self.rightport[best] if b else self.leftport[best]


class RefLpm:
    """Dictionary LPM over the original table: (addr & mask, plen) -> port."""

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
        return NONE


def verify_sample(rules, us, W, n_rand=50000, seed=42):
    """Spot check: first/middle/last address of every 20th rule plus n_rand
    random addresses; US lookup vs reference LPM."""
    import random
    ref = RefLpm(rules, W)
    mis = tested = 0
    step = max(1, len(rules) // 50000)
    for v, l, _ in rules[::step]:
        span = 1 << (W - l) if l < W else 1
        for ip in (v, v + span // 2, v + span - 1):
            if us.lookup(ip) != ref.lookup(ip):
                mis += 1
            tested += 1
    rng = random.Random(seed)
    for _ in range(n_rand):
        ip = rng.getrandbits(W)
        if us.lookup(ip) != ref.lookup(ip):
            mis += 1
        tested += 1
    return tested, mis


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    if not args:
        print(__doc__)
        return 1
    check = '--no-check' not in sys.argv
    out_path = None
    if '--out' in sys.argv:
        out_path = sys.argv[sys.argv.index('--out') + 1]

    t0 = time.time()
    rules = load_rules(args[0])
    print(f"[1] original rules: {len(rules):,}  ({time.time()-t0:.1f}s)", flush=True)

    us = US(32)
    for v, l, h in rules:
        us.insert(v, l, h)
    print(f"[2] trie nodes: {len(us.oldport):,}  ({time.time()-t0:.1f}s)", flush=True)

    us.compress()
    out = us.rules()
    print(f"[3] US compressed: {len(out):,} rules, ratio "
          f"{100.0*len(out)/len(rules):.2f}%  ({time.time()-t0:.1f}s)", flush=True)

    if out_path:
        with open(out_path, 'w') as f:
            for v, l, lp, rp in out:
                a = '.'.join(str((v >> s) & 255) for s in (24, 16, 8, 0))
                f.write(f"{a}/{l}\t{lp}\t{rp}\n")
        print(f"[3+] rules written to {out_path}", flush=True)

    if check:
        tested, mis = verify_sample(rules, us, 32)
        print(f"[4] sampled equivalence check: {tested:,} probes, {mis} mismatches",
              flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main() or 0)
