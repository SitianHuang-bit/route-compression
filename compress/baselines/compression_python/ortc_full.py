"""ortc_full.py - ORTC (Optimal Routing Table Constructor) on a sparse binary trie.

Full-table capable counterpart of ORTC.py (the interactive demo version is
limited to W <= 18 because it materializes all 2^(W+1) tree nodes). This
version keeps only the trie nodes that lie on real prefix paths, so it scales
to full BGP tables (W = 32, and W = 128 for IPv6).

Reference: R. Draves et al., "Constructing Optimal IP Routing Tables",
IEEE INFOCOM 1999. Three passes:
  1 normalization: every address inherits the next hop of its longest
    matching prefix (a missing subtree is uniformly colored by lpm(u));
  2 bottom-up: S(N) = intersection of the children's sets if non-empty,
    otherwise their union;
  3 top-down: if the parent's chosen hop lies in S(N), N emits no entry and
    inherits it; otherwise N picks a hop from S(N) and emits an entry.

Sparse-trie adaptation: a missing child of u stands for a whole subtree whose
addresses all resolve to lpm(u), so it contributes the singleton set
{lpm(u)} in pass 2 and, in pass 3, emits one entry at depth dep(u)+1 only if
chosen(u) differs from lpm(u).

Usage:
  python3 ortc_full.py <fib.txt> [--out rules.txt] [--no-check]
  fib.txt line format: a.b.c.d/len<TAB>nexthop   (nexthop: arbitrary token)
"""

import sys
import time
from array import array

DROP = -1      # hop id of the implicit "no route" color
NOEXACT = -2   # marker: the node itself carries no prefix


def load_rules(path):
    """Return (rules, hop2id, W): rules = [(addr, plen, hop_id)]; DROP is -1."""
    hop2id = {}
    rules = []
    W = 32
    with open(path) as f:
        for line in f:
            p = line.split()
            if len(p) < 2:
                continue
            a, l = p[0].split('/')
            if ':' in a:
                import ipaddress
                v = int(ipaddress.IPv6Address(a))
                W = 128
            else:
                v = 0
                for o in a.split('.'):
                    v = (v << 8) | int(o)
            l = int(l)
            v &= mask(l, W)
            tok = p[1]
            if tok in ("-", "--", "drop", "null0", "null", "blackhole"):
                hid = DROP
            else:
                if tok not in hop2id:
                    hop2id[tok] = len(hop2id)
                hid = hop2id[tok]
            rules.append((v, l, hid))
    return rules, hop2id, W


def mask(l, W):
    return ((1 << W) - 1) ^ ((1 << (W - l)) - 1) if l else 0


class Trie:
    """Unibit trie; node indices follow creation order, so parent < child and
    reverse index order is a valid post-order."""

    def __init__(self, W):
        self.W = W
        self.ch = [array('i', [-1]), array('i', [-1])]   # ch[bit][node]
        self.par = array('i', [-1])
        self.dep = array('i', [0])
        self.addr = [0]                                   # Python int (IPv6 needs 128 bits)
        self.exact = array('i', [NOEXACT])

    def new_node(self, p, d, a):
        self.ch[0].append(-1)
        self.ch[1].append(-1)
        self.par.append(p)
        self.dep.append(d)
        self.addr.append(a)
        self.exact.append(NOEXACT)
        return len(self.par) - 1

    def insert(self, v, plen, hid):
        u, W = 0, self.W
        for i in range(plen):
            b = (v >> (W - 1 - i)) & 1
            nx = self.ch[b][u]
            if nx == -1:
                na = self.addr[u] | (b << (W - self.dep[u] - 1))
                nx = self.new_node(u, self.dep[u] + 1, na)
                self.ch[b][u] = nx
            u = nx
        self.exact[u] = hid
        return u


def ortc_full(t, rules):
    n = len(t.par)
    W = t.W

    # ---- pass 1: normalization, top-down lpm propagation (parent < child) ----
    lpm = array('i', [DROP]) * n
    lpm[0] = t.exact[0] if t.exact[0] != NOEXACT else DROP
    for u in range(1, n):
        lpm[u] = t.exact[u] if t.exact[u] != NOEXACT else lpm[t.par[u]]

    # ---- pass 2: bottom-up usable-hop sets S(u) ----
    # A missing child contributes the singleton {lpm[u]}.
    S = [None] * n
    for u in range(n - 1, -1, -1):
        c0, c1 = t.ch[0][u], t.ch[1][u]
        if c0 == -1 and c1 == -1:
            S[u] = frozenset((lpm[u],))
            continue
        a = S[c0] if c0 != -1 else frozenset((lpm[u],))
        b = S[c1] if c1 != -1 else frozenset((lpm[u],))
        inter = a & b
        S[u] = inter if inter else (a | b)

    # ---- pass 3: top-down selection ----
    def pick(u):
        own = t.exact[u]
        if own != NOEXACT and own in S[u]:
            return own
        if DROP in S[u]:
            return DROP
        return min(S[u])

    chosen = array('i', [DROP]) * n
    entries = []                       # (addr, plen, hop_id)
    # Root: "no default entry" is legal because uncovered addresses drop anyway,
    # so DROP is preferred whenever it lies in S(root) (same policy as ORTC.py).
    chosen[0] = DROP if DROP in S[0] else pick(0)
    if chosen[0] != DROP:
        entries.append((0, 0, chosen[0]))
    for u in range(1, n):
        p = t.par[u]
        if chosen[p] in S[u]:
            chosen[u] = chosen[p]     # inherit the parent value; emit no entry
        else:
            chosen[u] = pick(u)
            entries.append((t.addr[u], t.dep[u], chosen[u]))
        # Missing children stand for uniform subtrees colored lpm[u].
        lu = lpm[u]
        if chosen[u] != lu:
            for b in (0, 1):
                if t.ch[b][u] == -1:
                    ca = t.addr[u] | (b << (W - t.dep[u] - 1))
                    entries.append((ca, t.dep[u] + 1, lu))
    return entries, lpm


class RefLpm:
    """Dictionary LPM over the original table: (addr & mask, plen) -> hop id."""

    def __init__(self, rules, W):
        self.W = W
        self.D = {}
        for v, l, h in rules:
            self.D[(v & mask(l, W), l)] = h

    def lookup(self, ip):
        D, W = self.D, self.W
        for l in range(W, -1, -1):
            h = D.get((ip & mask(l, W), l), NOEXACT)
            if h != NOEXACT:
                return h
        return DROP


class RuleSetLpm:
    """LPM over the compressed rule list, evaluated on a small trie whose
    exact field carries the rule hop."""

    def __init__(self, entries, W):
        self.t = Trie(W)
        for v, l, h in entries:
            self.t.insert(v, l, h)

    def lookup(self, ip):
        t, W = self.t, self.t.W
        u, best = 0, t.exact[0]
        for i in range(W):
            b = (ip >> (W - 1 - i)) & 1
            u = t.ch[b][u]
            if u == -1:
                break
            if t.exact[u] != NOEXACT:
                best = t.exact[u]
        return best if best != NOEXACT else DROP


def verify_sample(rules, entries, W, n_rand=50000, seed=42):
    """Spot check: first/middle/last address of every 20th original rule plus
    n_rand random addresses, reference LPM vs compressed LPM."""
    import random
    ref = RefLpm(rules, W)
    cmp_lpm = RuleSetLpm(entries, W)
    mis = tested = 0
    step = max(1, len(rules) // 50000)
    for v, l, _ in rules[::step]:
        span = 1 << (W - l) if l < W else 1
        for ip in (v, v + span // 2, v + span - 1):
            if ref.lookup(ip) != cmp_lpm.lookup(ip):
                mis += 1
            tested += 1
    rng = random.Random(seed)
    for _ in range(n_rand):
        ip = rng.getrandbits(W)
        if ref.lookup(ip) != cmp_lpm.lookup(ip):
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
    rules, hop2id, W = load_rules(args[0])
    print(f"[1] original rules: {len(rules):,}, unique next hops: {len(hop2id):,}, "
          f"width W={W}  ({time.time()-t0:.1f}s)", flush=True)

    t = Trie(W)
    for v, l, h in rules:
        t.insert(v, l, h)
    print(f"[2] sparse trie: {len(t.par):,} nodes  ({time.time()-t0:.1f}s)", flush=True)

    entries, _ = ortc_full(t, rules)
    n0, n1 = len(rules), len(entries)
    print(f"[3] ORTC compressed: {n1:,} entries, ratio {100.0*n1/n0:.2f}% "
          f"({n0:,} -> {n1:,})  ({time.time()-t0:.1f}s)", flush=True)

    if out_path:
        id2hop = {i: tok for tok, i in hop2id.items()}
        with open(out_path, 'w') as f:
            for v, l, h in entries:
                if W == 32:
                    a = '.'.join(str((v >> s) & 255) for s in (24, 16, 8, 0))
                else:
                    import ipaddress
                    a = str(ipaddress.IPv6Address(v))
                f.write(f"{a}/{l}\t{id2hop.get(h, 'null0')}\n")
        print(f"[3+] rules written to {out_path}", flush=True)

    if check:
        tested, mis = verify_sample(rules, entries, W)
        print(f"[4] sampled equivalence check: {tested:,} probes, {mis} mismatches",
              flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main() or 0)
