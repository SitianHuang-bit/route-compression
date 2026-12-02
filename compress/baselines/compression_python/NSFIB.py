"""Weighted NSFIB aggregation with GSPO next hops — reference implementation.

Faithful Python port of:

  Q. Li, Y. Wu, J. Duan, J. Yang, Y. Jiang,
  "Weighted NSFIB Aggregation With Generalized Next Hop of Strict Partial Order",
  IEEE Transactions on Network and Service Management, 19(2):890-904, 2022.
  DOI: 10.1109/TNSM.2022.3150389

Map from the paper to this file
-------------------------------
  II-B  SPO next hop ................... Graph.spt() + _spo_ok()
  II-D  GSPO next hop (Definition 1) ... gspo_next_hops()
  II-E  NSFIB entries, aggregatable cell, optimal substructure ... RadixNode / weighted DP
  III-B Determination rule ............. gspo_next_hops() marking step
  III-C Algorithm 1 GSPO-Nexthop ....... gspo_next_hops()
        Algorithm 2 GSPO-Gen ........... same function (path_metric="bfs" = literal pseudocode)
  IV-B  Local path stretch, Eq. (1) .... NSFIBAggregator.strl()
  IV-C  Algorithm 3 Weighted NSFIB ..... NSFIBAggregator.run()
  IV-D  Algorithm 4 Online Update ...... NSFIBAggregator.update_from()

Only the Python standard library is used; no numpy/scipy.

Notation
--------
Rs   source router (whose FIB is being aggregated)
Rd   egress router of a prefix (never changes under aggregation)
Rn   candidate GSPO next hop (a tunnel endpoint inside the AS)
A_v  selectable next hops for tree node / router v
G    number of aggregatable cells = FIB entries after aggregation
S    accumulated local path stretch (the paper's "weight")
"""

from __future__ import annotations

import heapq
from typing import Dict, Iterable, List, Sequence, Tuple

INF = float("inf")
EPS = 1e-9
LOCAL = -1  # sentinel: Rs itself is the egress, the prefix is delivered locally


# ---------------------------------------------------------------------------
# Router graph
# ---------------------------------------------------------------------------


class Graph:
    """Undirected weighted router graph of one AS (the OSPF link-state view)."""

    def __init__(self, n: int, ids: Sequence[int] | None = None):
        self.n = n
        self.adj: List[List[Tuple[int, float]]] = [[] for _ in range(n)]
        # OSPF-style router IDs, used only for the strict-partial-order tie-break.
        self.ids = list(ids) if ids is not None else list(range(n))

    def add_edge(self, u: int, v: int, w: float) -> None:
        self.adj[u].append((v, w))
        self.adj[v].append((u, w))

    # -- shortest paths -----------------------------------------------------

    def dijkstra(self, src: int) -> Tuple[List[float], List[int]]:
        dist = [INF] * self.n
        parent = [-1] * self.n
        dist[src] = 0.0
        pq = [(0.0, src)]
        adj = self.adj
        while pq:
            d, u = heapq.heappop(pq)
            if d > dist[u] + EPS:
                continue
            for v, w in adj[u]:
                nd = d + w
                if nd < dist[v] - EPS:
                    dist[v] = nd
                    parent[v] = u
                    heapq.heappush(pq, (nd, v))
        return dist, parent

    def spt(self, src: int) -> Tuple[List[float], List[int], List[List[int]]]:
        """Shortest path tree rooted at `src`; returns (dist, parent, children)."""
        dist, parent = self.dijkstra(src)
        children: List[List[int]] = [[] for _ in range(self.n)]
        for v in range(self.n):
            if parent[v] >= 0:
                children[parent[v]].append(v)
        return dist, parent, children

    def hop_dist(self, src: int) -> List[int]:
        """Unweighted hop count, used for the k-hop candidate restriction."""
        hops = [-1] * self.n
        hops[src] = 0
        queue = [src]
        for u in queue:
            for v, _ in self.adj[u]:
                if hops[v] < 0:
                    hops[v] = hops[u] + 1
                    queue.append(v)
        return hops

    def bfs_path_cost(self, src: int) -> List[float]:
        """Cost of the path taken by a FIFO BFS tree (Algorithm 2 literally).

        On a weighted graph a first-visit-wins BFS does not compute shortest
        paths, so this is a conservative (never smaller) estimate of dist().
        Kept only to reproduce the pseudocode verbatim.
        """
        cost = [INF] * self.n
        cost[src] = 0.0
        seen = [False] * self.n
        seen[src] = True
        queue = [src]
        for u in queue:
            for v, w in self.adj[u]:
                if not seen[v]:
                    seen[v] = True
                    cost[v] = cost[u] + w
                    queue.append(v)
        return cost


# ---------------------------------------------------------------------------
# GSPO next hops  (Section III, Algorithms 1 and 2)
# ---------------------------------------------------------------------------


def _spo_ok(dist_x: float, dist_s: float, id_x: int, id_s: int) -> bool:
    """x ≺_Rd s : strictly closer to the destination; router ID breaks ties."""
    if dist_x < dist_s - EPS:
        return True
    return abs(dist_x - dist_s) <= EPS and id_x < id_s


def gspo_next_hops(
    g: Graph,
    rs: int,
    k: int = 4,
    path_metric: str = "shortest",
) -> List[frozenset]:
    """Algorithm 1 (GSPO-Nexthop) driving Algorithm 2 (GSPO-Gen).

    Returns A[v] for every router v: all Rn with Rn ≺_v Rs, i.e. every router
    that v may tunnel a packet to without moving away from v.

    k            -- candidates are routers within k hops of Rs; the paper fixes
                    k = 4 because Fig. 11 shows no further gain (their k=4 has
                    54-115 candidates and 48-95 tunnels per router).
    path_metric  -- "shortest" applies Definition 1 exactly (dist(Rn,R) from
                    Dijkstra); "bfs" reproduces the pseudocode's BFS path cost,
                    which is conservative and may yield fewer next hops.

    Determination rule (Section III-B): Rn may serve the whole SPT subtree
    T(R) iff cost(Rn -> R) < dist(Rs, R), or equal with ID(Rn) < ID(Rs).
    For a descendant Ri, dist(Rn,Ri) = dist(Rn,R) + dist(R,Ri) and
    dist(Rs,Ri) = dist(Rs,R) + dist(R,Ri), so the inequality is inherited:
    marking the subtree is sound (this is the paper's O(n) step in Algorithm 2).
    """
    if path_metric not in ("shortest", "bfs"):
        raise ValueError("path_metric must be 'shortest' or 'bfs'")

    dist_s, _parent, children = g.spt(rs)
    hops = g.hop_dist(rs)
    candidates = [v for v in range(g.n) if 0 <= hops[v] <= k]

    A: List[set] = [set() for _ in range(g.n)]
    id_s = g.ids[rs]
    marked = [False] * g.n

    for rn in candidates:
        if rn == rs:
            continue
        cost = g.dijkstra(rn)[0] if path_metric == "shortest" else g.bfs_path_cost(rn)
        id_rn = g.ids[rn]
        any_mark = False
        for v in range(g.n):
            if cost[v] < INF and _spo_ok(cost[v], dist_s[v], id_rn, id_s):
                marked[v] = True
                any_mark = True
        if not any_mark:
            continue
        # One O(n) pass per candidate to mark every SPT subtree.
        stack = [(rs, False)]
        while stack:
            v, inside = stack.pop()
            inside = inside or marked[v]
            if inside:
                A[v].add(rn)
            for c in children[v]:
                stack.append((c, inside))
        for v in range(g.n):
            marked[v] = False

    return [frozenset(s) for s in A]


def single_nexthop_sets(g: Graph, rs: int) -> List[frozenset]:
    """Baseline "Single": only the optimal SPT next hop (|A_v| = 1).

    Same DP as the weighted algorithm with a singleton candidate set, i.e. the
    single-next-hop aggregation family (ORTC / SMALTA class) inside the paper's
    model. Fig. 16 reports R = 22%-35% for this baseline on AS6447.
    """
    _dist, parent, _children = g.spt(rs)
    A: List[frozenset] = []
    for v in range(g.n):
        x = v
        while parent[x] != rs and parent[x] >= 0:
            x = parent[x]
        A.append(frozenset((x,)) if parent[x] == rs else frozenset())
    return A


# ---------------------------------------------------------------------------
# Radix tree over prefixes (the NSFIB tree, Section II-E)
# ---------------------------------------------------------------------------


class RadixNode:
    __slots__ = (
        "value",
        "plen",
        "egress",
        "children",
        "parent",
        "A",
        "index",
        "G",
        "S",
        "best_idx",
        "best_G",
        "best_S",
        "nh",
        "bits",
    )

    def __init__(self, value: int, plen: int, egress: int):
        self.value = value           # prefix as an integer, host bits cleared
        self.plen = plen             # prefix length
        self.egress = egress         # egress router Rd of this prefix
        self.bits = 32               # address width; overwritten by build_radix_forest for IPv6
        self.children: List["RadixNode"] = []
        self.parent: "RadixNode | None" = None
        self.A: Tuple[int, ...] = ()  # selectable next hops (router ids)
        self.index: Dict[int, int] = {}  # next hop -> position in A
        self.G: List[int] = []
        self.S: List[float] = []
        self.best_idx = 0
        self.best_G = 0
        self.best_S = 0.0
        self.nh = LOCAL              # next hop of the cell covering this node

    @property
    def prefix(self) -> str:
        b = self.bits
        if self.plen == 0:
            return "::/0" if b > 32 else "0.0.0.0/0"
        n = (self.value >> (b - self.plen)) << (b - self.plen)
        if b > 32:
            parts = [(n >> (b - 16 * (i + 1))) & 0xFFFF for i in range(b // 16)]
            return ":".join("%x" % p for p in parts) + "/%d" % self.plen
        return f"{n >> 24 & 255}.{n >> 16 & 255}.{n >> 8 & 255}.{n & 255}/{self.plen}"


def _contains(anc: RadixNode, value: int, plen: int, max_bits: int) -> bool:
    if anc.plen > plen:
        return False
    shift = max_bits - anc.plen
    return (value >> shift) == (anc.value >> shift)


def build_radix_forest(
    entries: Iterable[Tuple[int, int, int]], max_bits: int = 32
) -> List[RadixNode]:
    """Build the compressed radix tree; returns the list of top-level nodes.

    `entries` are (prefix_value, prefix_len, egress). The parent of a node is
    the longest proper prefix present in the set — exactly the radix tree the
    NSFIB algorithm runs on (only real FIB entries become tree nodes, so a cell
    never spans address space that has its own more specific entry).
    """
    uniq: Dict[Tuple[int, int], int] = {}
    for value, plen, egress in entries:
        key = (value, plen)
        uniq.setdefault(key, egress)

    items = sorted(uniq.items(), key=lambda kv: (kv[0][0], kv[0][1]))
    roots: List[RadixNode] = []
    stack: List[RadixNode] = []

    for (value, plen), egress in items:
        node = RadixNode(value, plen, egress)
        node.bits = max_bits
        while stack and not _contains(stack[-1], value, plen, max_bits):
            stack.pop()
        if stack:
            node.parent = stack[-1]
            stack[-1].children.append(node)
        else:
            roots.append(node)
        stack.append(node)

    if not roots:
        raise ValueError("empty prefix set")
    return roots


def postorder(roots: Sequence[RadixNode]) -> List[RadixNode]:
    out: List[RadixNode] = []
    stack = list(roots)
    while stack:
        node = stack.pop()
        out.append(node)
        stack.extend(node.children)
    out.reverse()
    return out


def iter_nodes(roots: Sequence[RadixNode]) -> Iterable[RadixNode]:
    for root in roots:
        stack = [root]
        while stack:
            node = stack.pop()
            yield node
            stack.extend(node.children)


# ---------------------------------------------------------------------------
# Weighted NSFIB aggregation (Section IV, Algorithm 3)
# ---------------------------------------------------------------------------


class NSFIBAggregator:
    """Weighted NSFIB aggregation for one source router Rs."""

    def __init__(
        self,
        graph: Graph,
        rs: int,
        A_by_router: Sequence[frozenset],
        egresses: Sequence[int],
    ):
        self.g = graph
        self.rs = rs
        self.A_by_router = A_by_router
        self.dist_s = graph.dijkstra(rs)[0]
        # dist(Rd, .) for every egress, needed by Eq. (1)
        self._dist_from: Dict[int, List[float]] = {
            e: graph.dijkstra(e)[0] for e in egresses
        }
        self._strl_cache: Dict[Tuple[int, int], float] = {}
        self.nodes: List[RadixNode] = []

    # -- Eq. (1) ------------------------------------------------------------

    def strl(self, x: int, egress: int) -> float:
        """Local path stretch of next hop x towards egress Rd.

        StrL(Rn) = (dist(Rs,Rn) + dist(Rn,Rd) - dist(Rs,Rd)) / dist(Rs,Rd)
        """
        if egress == self.rs or x == LOCAL:
            return 0.0
        key = (x, egress)
        hit = self._strl_cache.get(key)
        if hit is not None:
            return hit
        if egress not in self._dist_from:  # egress introduced by an update
            self._dist_from[egress] = self.g.dijkstra(egress)[0]
        d_sd = self.dist_s[egress]
        val = (self.dist_s[x] + self._dist_from[egress][x] - d_sd) / d_sd
        if -1e-9 < val < 0:
            val = 0.0
        self._strl_cache[key] = val
        return val

    # -- tree preparation ---------------------------------------------------

    def prepare(self, roots: Sequence[RadixNode]) -> None:
        self.nodes = postorder(roots)
        for node in self.nodes:
            if node.egress == self.rs:
                node.A = (LOCAL,)
            else:
                A = self.A_by_router[node.egress]
                if not A:
                    raise RuntimeError(
                        f"egress {node.egress} has no candidate next hop (unreachable?)"
                    )
                node.A = tuple(sorted(A))
            node.index = {x: i for i, x in enumerate(node.A)}
            node.G = [0] * len(node.A)
            node.S = [0.0] * len(node.A)

    # -- Algorithm 3, lines 2-16 -------------------------------------------

    def _eval(self, r: RadixNode) -> None:
        A, G, S = r.A, r.G, r.S
        for i, x in enumerate(A):
            g = 1
            s = self.strl(x, r.egress) if x != LOCAL else 0.0
            for c in r.children:
                # LOCAL only ever appears in A when the node's egress is Rs
                # itself (prepare() above), so a LOCAL parent can only merge a
                # child that is also local -- which is the correct behaviour.
                jx = c.index.get(x, -1)
                if jx >= 0 and c.G[jx] == c.best_G:
                    # G_x(c) equals the optimum on T(c): absorbing C*_x(c) into
                    # r's cell is free in cell count and saves exactly one entry
                    # (Algorithm 3, lines 9-10). Using this test instead of the
                    # pseudocode's "x == y" is what the prose says ("if Gx(c)
                    # equals the optimal aggregation") and it keeps the DP
                    # optimal in G -- with a literal x==y test a larger candidate
                    # set can paradoxically produce more cells, because ties are
                    # broken by S and the parent then fails to merge.
                    g += c.G[jx] - 1
                    s += c.S[jx]
                else:
                    j = c.best_idx
                    g += c.G[j]      # child keeps its own cell (line 12)
                    s += c.S[j]
            G[i] = g
            S[i] = s
        best = min(range(len(A)), key=lambda i: (G[i], S[i]))
        r.best_idx, r.best_G, r.best_S = best, G[best], S[best]

    def run(self, roots: Sequence[RadixNode], capacity: int | None = None) -> None:
        """Bottom-up DP on the whole forest.

        capacity is the paper's U (FIB size limit). None reproduces the
        "minimize FIB size" setting of Figs. 9-13; an integer reproduces the
        "minimize stretch subject to |FIB| <= U" setting of Figs. 14-15.
        """
        self.prepare(roots)
        for r in self.nodes:
            self._eval(r)
        self.reselect(roots, capacity)

    def reselect(self, roots: Sequence[RadixNode], capacity: int | None) -> None:
        """Re-apply the capacity constraint without redoing the bottom-up DP.

        The DP itself is capacity-independent (it fills G_x and S_x for every
        node and every candidate); U only enters at the root selection, which is
        exactly how the paper sweeps Figs. 14-15.
        """
        self.choice = self._select(roots, capacity)
        self.total_G = sum(roots[i].G[self.choice[i]] for i in range(len(roots)))
        self.total_S = sum(roots[i].S[self.choice[i]] for i in range(len(roots)))

    # -- root selection -----------------------------------------------------

    def _options(self, node: RadixNode) -> List[Tuple[int, float, int]]:
        """(G, S, index) options of one subtree, Pareto-reduced."""
        pairs = sorted(
            (node.G[i], node.S[i], i) for i in range(len(node.A))
        )
        out: List[Tuple[int, float, int]] = []
        best_s = INF
        for g, s, i in pairs:
            if s < best_s - EPS:
                best_s = s
                out.append((g, s, i))
        return out

    def _select(self, roots: Sequence[RadixNode], capacity: int | None) -> List[int]:
        if capacity is None:
            return [r.best_idx for r in roots]

        # Multiple top-level prefixes -> multiple independent subtrees, and the
        # capacity is global, so combine them with a multiple-choice knapsack
        # over the Pareto frontiers (fast: frontiers stay tiny).
        frontier: List[Tuple[int, float, Tuple[int, ...]]] = [(0, 0.0, ())]
        for r in roots:
            options = self._options(r)
            cand: Dict[int, Tuple[float, Tuple[int, ...]]] = {}
            for g0, s0, ch in frontier:
                for g1, s1, i in options:
                    g = g0 + g1
                    if g > capacity:
                        continue
                    s = s0 + s1
                    if g not in cand or s < cand[g][0]:
                        cand[g] = (s, ch + (i,))
            if not cand:  # cannot fit so far: give up on this subtree's optimum
                cand = {
                    g0 + g1: (s0 + s1, ch + (i,))
                    for g0, s0, ch in frontier
                    for g1, s1, i in self._options(r)
                }
            pruned: List[Tuple[int, float, Tuple[int, ...]]] = []
            best_s = INF
            for g in sorted(cand):
                s, ch = cand[g]
                if s < best_s - EPS:
                    best_s = s
                    pruned.append((g, s, ch))
            frontier = pruned
        if not frontier:
            return [r.best_idx for r in roots]
        return list(min(frontier, key=lambda t: (t[1], t[0]))[2])

    # -- back-tracing (Algorithm 3, lines 17-18) ---------------------------

    def extract(self, roots: Sequence[RadixNode]) -> List[dict]:
        """Materialize F_aggr: one entry per aggregatable cell."""
        entries: List[dict] = []
        stack = [(r, r.A[self.choice[i]], True) for i, r in enumerate(roots)]
        while stack:
            node, nh, starts_cell = stack.pop()
            node.nh = nh
            if starts_cell:
                entries.append(
                    {
                        "prefix": node.prefix,
                        "value": node.value,
                        "plen": node.plen,
                        "nexthop": nh,
                        "egress": node.egress,
                    }
                )
            for c in node.children:
                jx = c.index.get(nh, -1)
                if jx >= 0 and c.G[jx] == c.best_G:
                    stack.append((c, nh, False))   # same cell
                else:
                    stack.append((c, c.A[c.best_idx], True))
        entries.sort(key=lambda e: (e["plen"], e["value"]))
        return entries

    # -- metrics ------------------------------------------------------------

    def stats(self, entries: Sequence[dict], n_prefixes: int) -> dict:
        """Residual ratio plus the local stretch actually realised per prefix."""
        total = 0.0
        worst = 0.0
        worst_prefix = ""
        stretched = 0
        for node in self.nodes:
            st = self.strl(node.nh, node.egress)
            total += st
            if st > EPS:
                stretched += 1
            if st > worst:
                worst = st
                worst_prefix = node.prefix
        n = max(1, n_prefixes)
        return {
            "entries": len(entries),
            "n_prefixes": n_prefixes,
            "R": len(entries) / n,
            "mean_stretch": total / n,
            "max_stretch": worst,
            "max_stretch_prefix": worst_prefix,
            "stretched_frac": stretched / n,
        }

    # -- Algorithm 4 --------------------------------------------------------

    def update_from(self, node: RadixNode, roots: Sequence[RadixNode],
                    capacity: int | None = None) -> None:
        """Online update: refresh G/S from `node` up to the root only.

        Prefix insertion, withdrawal and egress change all reduce to this
        bottom-up refresh (Algorithm 4), because the child sub-problems are
        unaffected by an update above them.
        """
        r: RadixNode | None = node
        while r is not None:
            self._eval(r)
            r = r.parent
        self.choice = self._select(roots, capacity)
        self.total_G = sum(roots[i].G[self.choice[i]] for i in range(len(roots)))
        self.total_S = sum(roots[i].S[self.choice[i]] for i in range(len(roots)))


# ---------------------------------------------------------------------------
# Convenience wrapper
# ---------------------------------------------------------------------------


def aggregate(
    graph: Graph,
    rs: int,
    prefixes: Sequence[Tuple[int, int, int]],
    mode: str = "gspo",
    k: int = 4,
    capacity: int | None = None,
    path_metric: str = "shortest",
    max_bits: int = 32,
) -> Tuple[List[dict], dict, List[RadixNode], NSFIBAggregator]:
    """prefixes -> selectable next hops -> weighted DP -> F_aggr + metrics.

    mode: "gspo" (k-hop generalized next hops), "dsc" (direct neighbours only,
    identical to k=1), "single" (optimal next hop only).

    max_bits: address width, 32 = IPv4, 128 = IPv6. It only affects ancestor
    determination in the radix forest; the DP and candidate-set generation are width-independent.
    """
    egresses = sorted({e for _, _, e in prefixes})
    if mode == "single":
        A = single_nexthop_sets(graph, rs)
    elif mode == "dsc":
        A = gspo_next_hops(graph, rs, k=1, path_metric=path_metric)
    elif mode == "gspo":
        A = gspo_next_hops(graph, rs, k=k, path_metric=path_metric)
    else:
        raise ValueError("mode must be 'gspo', 'dsc' or 'single'")

    roots = build_radix_forest(prefixes, max_bits)
    agg = NSFIBAggregator(graph, rs, A, egresses)
    agg.run(roots, capacity=capacity)
    entries = agg.extract(roots)
    st = agg.stats(entries, len(set((v, l) for v, l, _ in prefixes)))
    return entries, st, roots, agg


def frontier(roots: Sequence[RadixNode], agg: NSFIBAggregator) -> List[Tuple[int, float]]:
    """Global (G, S) lower envelope — the compression-vs-stretch curve.

    Every point is an aggregation Algorithm 3 can actually output for some
    capacity U; plot 1 - G/|F| against the implied mean stretch and you get
    the paper's Figs. 14-15 in one shot.
    """
    frontier_: List[Tuple[int, float, Tuple[int, ...]]] = [(0, 0.0, ())]
    for r in roots:
        cand: Dict[int, Tuple[float, Tuple[int, ...]]] = {}
        for g0, s0, ch in frontier_:
            for g1, s1, i in agg._options(r):
                g = g0 + g1
                if g not in cand or s0 + s1 < cand[g][0]:
                    cand[g] = (s0 + s1, ch + (i,))
        pruned: List[Tuple[int, float, Tuple[int, ...]]] = []
        best_s = INF
        for g in sorted(cand):
            s, ch = cand[g]
            if s < best_s - EPS:
                best_s = s
                pruned.append((g, s, ch))
        frontier_ = pruned
    return [(g, s) for g, s, _ in frontier_]
