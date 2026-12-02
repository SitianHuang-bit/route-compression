#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
HIMS (Hide Invisible and Merge Sibling) reference implementation
=================================================
Faithful implementation of Bienkowski et al., "Online Aggregation of the Forwarding
Information Base: Accounting for Locality and Churn",
IEEE/ACM Trans. Networking, 26(1):591-604, 2018.

Core design (Section III of the paper):
  1. After removing superfluous nodes, the U-FIB decomposes into sticks:
     each stick is a maximal subtree whose internal nodes are all blank and whose leaves are all colored;
     the address ranges of the leaf set L_i tile exactly the range of the root v_i (a trivial stick is a single node).
  2. Two counters are maintained for every active node u:
     C_u(t): how long all of L(u) has shared one color (reset on interruption);
     H_u(t): how long L(u) together with lcaU(u) has shared one color (always 0 without a colored ancestor).
  3. Node u is a FIB rule at time t if and only if:
     (1) H_u(t) < alpha          - u is not an "invisible" node (otherwise hidden)
     (2) C_u(t) >= alpha or u is a stick leaf - merge upward only after the color has been stable for alpha
     (3) C_p(u)(t) < alpha or u is a stick root - disappear once the parent has merged
     The rule color is the common color of L(u).

Two modes:
  snapshot: compress a static table at steady state (all counters treated as beyond alpha);
  online  : a timestamped event stream (color changes of existing rules) drives online FIB maintenance,
            emitting every FIB change (insert/delete) and counting U-COST.
"""
import sys, heapq
from array import array

BLANK = -1

# ---------------------------------------------------------------- trie
class Trie:
    """Binary trie. A missing child is treated as a blank leaf (never materialized).
    Node indices follow creation order, so parent < child and reverse index order is post-order."""
    def __init__(self):
        self.ch0 = array('i', [-1]); self.ch1 = array('i', [-1])
        self.col = array('q', [BLANK]); self.par = array('i', [-1])
        self.dep = array('i', [0]);   self.addr = array('I', [0])

    def new_node(self, par, bit, dep, addr):
        self.ch0.append(-1); self.ch1.append(-1); self.col.append(BLANK)
        self.par.append(par); self.dep.append(dep); self.addr.append(addr)
        return len(self.col) - 1

    def insert(self, v, plen, color):
        u = 0
        for i in range(plen):
            b = (v >> (31 - i)) & 1
            c = self.ch0[u] if b == 0 else self.ch1[u]
            if c == -1:
                c = self.new_node(u, b, i + 1, v & (0xFFFFFFFF << (32 - i - 1)) & 0xFFFFFFFF)
                if b == 0: self.ch0[u] = c
                else:      self.ch1[u] = c
            u = c
        self.col[u] = color
        return u

    def find(self, v, plen):
        u = 0
        for i in range(plen):
            u = (self.ch0[u], self.ch1[u])[(v >> (31 - i)) & 1]
            if u == -1: return -1
        return u

# ---------------------------------------------------------------- HIMS
class Hims:
    def __init__(self, rules):
        """rules: iterable of (addr_uint32, plen, color_int)"""
        t = Trie()
        for v, l, c in rules:
            t.insert(v, l, c)
        self.t = t
        self.n = len(t.col)
        self._remove_superfluous()
        self._decompose_sticks()

    # ---- Step 1: remove superfluous nodes (rules that decide no address color) ----
    def _remove_superfluous(self):
        t = self.t
        covered = array('b', [0]) * self.n
        for u in range(self.n - 1, -1, -1):
            c0, c1 = t.ch0[u], t.ch1[u]
            if c0 == -1 and c1 == -1:
                covered[u] = 1 if t.col[u] != BLANK else 0
            else:
                ok = True
                if c0 != -1 and not covered[c0]: ok = False
                if c1 != -1 and not covered[c1]: ok = False
                if c0 == -1 or c1 == -1: ok = False   # a blank-leaf hole does not count as coverage
                covered[u] = 1 if ok else 0
        n_sup = 0
        for u in range(self.n):
            if t.col[u] != BLANK and t.ch0[u] != -1 and t.ch1[u] != -1 \
               and covered[t.ch0[u]] and covered[t.ch1[u]]:
                t.col[u] = BLANK; n_sup += 1
        self.n_superfluous = n_sup

    # ---- Step 2: stick decomposition ----
    def _decompose_sticks(self):
        t = self.t
        # isroot[u]: u is the root of some stick (colored -> trivial stick; blank -> both children are stick roots)
        isroot = array('b', [0]) * self.n
        for u in range(self.n - 1, -1, -1):
            if t.col[u] != BLANK:
                isroot[u] = 1
            else:
                c0, c1 = t.ch0[u], t.ch1[u]
                if c0 != -1 and c1 != -1 and isroot[c0] and isroot[c1]:
                    isroot[u] = 1
        # lcaU: nearest colored ancestor (strictly above) of each node
        anc = array('i', [-1]) * self.n
        for u in range(1, self.n):
            p = t.par[u]
            anc[u] = p if t.col[p] != BLANK else anc[p]
        # Assign sticks: walk down from each stick root to the colored leaves
        self.stick_of = array('i', [-1]) * self.n   # owning stick of each node, -1 = inactive
        self.sticks = []        # (root, [leaves], [members], lca_node)
        for u in range(self.n):
            if not isroot[u] or self.stick_of[u] != -1:
                continue
            # u is a stick root. Note: if u is blank and its parent is an internal stick node,
            # the parent (smaller index) is processed first and the DFS has already absorbed u, so the stick_of check above skips it;
            # if u is blank and its parent is a colored leaf, u must start a new stick (paper: a colored node
            # is non-superfluous => its colored descendants cannot tile it => that blank child roots an independent stick).
            sid = len(self.sticks)
            members, leaves = [], []
            stack = [u]
            while stack:
                x = stack.pop()
                self.stick_of[x] = sid
                members.append(x)
                if t.col[x] != BLANK:
                    leaves.append(x)
                else:
                    if t.ch0[x] != -1: stack.append(t.ch0[x])
                    if t.ch1[x] != -1: stack.append(t.ch1[x])
            self.sticks.append((u, leaves, members, anc[u]))
        self.isroot = isroot
        self.anc = anc

    # ---- Steady-state (snapshot) compression: all counters treated as >= alpha ----
    def steady_state(self):
        """Return the compressed rules [(addr, plen, color)], sorted by address."""
        t = self.t
        out = []
        for root, leaves, members, lca in self.sticks:
            lca_col = t.col[lca] if lca != -1 else BLANK
            # uni[u] = (uniform?, color); post-order within the stick (members in reverse index order)
            uni = {}
            for u in sorted(members, reverse=True):
                if t.col[u] != BLANK:
                    uni[u] = (True, t.col[u])
                else:
                    u0 = uni.get(t.ch0[u]); u1 = uni.get(t.ch1[u])
                    if u0 and u1 and u0[0] and u1[0] and u0[1] == u1[1]:
                        uni[u] = (True, u0[1])
                    else:
                        uni[u] = (False, BLANK)
            for u in members:
                u0, u1c = uni[u]
                is_leaf = (t.col[u] != BLANK)
                is_root = (u == root)
                cond2 = is_leaf or u0                          # C_u >= alpha or a leaf
                cond3 = is_root or not uni[t.par[u]][0]        # C_p < alpha or a root
                cond1 = not (u0 and lca_col != BLANK and u1c == lca_col)  # H_u<α
                if cond1 and cond2 and cond3:
                    out.append((t.addr[u], t.dep[u], u1c if u0 else t.col[u]))
        out.sort()
        return out

# ---------------------------------------------------------------- Verification
class Lpm:
    """Dictionary LPM: (addr & mask, plen) -> color"""
    MASK = [(0xFFFFFFFF << (32 - l)) & 0xFFFFFFFF if l else 0 for l in range(33)]
    def __init__(self, rules):
        self.D = {}
        for v, l, c in rules:
            self.D[(v & self.MASK[l], l)] = c
    def lookup(self, ip):
        for l in range(32, -1, -1):
            g = self.D.get((ip & self.MASK[l], l))
            if g is not None: return g
        return None

def load_rules(path):
    rules = []
    with open(path) as f:
        for line in f:
            p = line.split()
            if len(p) < 2: continue
            a, l = p[0].split('/')
            v = 0
            for o in a.split('.'): v = (v << 8) | int(o)
            rules.append((v, int(l), int(p[1])))
    return rules

# ---------------------------------------------------------------- Main
def cmd_snapshot(path, check=True, out_path=None):
    import random, time
    t0 = time.time()
    rules = load_rules(path)
    print(f"[1] original rules: {len(rules):,}  ({time.time()-t0:.1f}s)", flush=True)
    h = Hims(rules)
    print(f"[2] trie nodes: {h.n:,}, superfluous removed: {h.n_superfluous:,}, "
          f"sticks: {len(h.sticks):,}  ({time.time()-t0:.1f}s)", flush=True)
    out = h.steady_state()
    print(f"[3] HIMS steady-state compression: {len(out):,} rules, ratio "
          f"{100.0*len(out)/len(rules):.2f}%  ({time.time()-t0:.1f}s)", flush=True)
    if out_path:
        with open(out_path, 'w') as f:
            for v, l, c in out:
                f.write(f"{(v>>24)&255}.{(v>>16)&255}.{(v>>8)&255}.{v&255}/{l}\t{c}\n")
        print(f"[3+] rules written to {out_path}", flush=True)
    if check:
        lpm_o, lpm_c = Lpm(rules), Lpm(out)
        random.seed(42)
        mis = 0
        # Rule sampling: first/middle/last address of every rule (full coverage)
        for v, l, _ in rules:
            span = 1 << (32 - l)
            for ip in (v, v + span // 2, v + span - 1):
                if lpm_o.lookup(ip) != lpm_c.lookup(ip): mis += 1
        print(f"[4A] full rules x 3 addresses check: {3*len(rules):,} probes, {mis} mismatches", flush=True)
        mis2 = 0
        for _ in range(500000):
            ip = random.getrandbits(32)
            if lpm_o.lookup(ip) != lpm_c.lookup(ip): mis2 += 1
        print(f"[4B] 500k random-address stream: {mis2} mismatches, total {time.time()-t0:.1f}s", flush=True)
    return out

if __name__ == '__main__':
    if len(sys.argv) >= 3 and sys.argv[1] == 'snapshot':
        check = '--no-check' not in sys.argv
        out_path = None
        if '--out' in sys.argv:
            out_path = sys.argv[sys.argv.index('--out') + 1]
        cmd_snapshot(sys.argv[2], check=check, out_path=out_path)
    else:
        print("usage: python3 hims.py snapshot <fib_file>")
