# BASELINES.md — Baseline Implementation Notes

This repository accompanies the paper *Location-Based Prefix Aggregation in
Satellite-Ground Networks*. For every baseline we state the mechanism of its
reference paper and disclose all deviations of our implementation, so that the
experimental results can be reviewed and reproduced fairly.

## Baseline 1: HIMS (Bienkowski et al., IEEE/ACM ToN 2018)

**Paper mechanism.** After superfluous nodes are removed, the U-FIB decomposes
into sticks — maximal subtrees whose internal nodes are all blank and whose
leaves are all colored. Each active node maintains two counters: C, the time
its leaf set has continuously shared one color, and H, the time the leaf set
together with the nearest colored ancestor has continuously shared one color.
Three conditions on these counters decide online whether a node is a FIB rule,
with an O(w)-competitive update cost.

**Disclosed deviations.** None. The implementation is complete and covers both
the snapshot and the online modes.

## Baseline 2: US (Zhang et al., Computer Networks 2016)

**Paper mechanism.** Every trie node keeps oldport (the next hop before
compression) and leftport/rightport (the two next hops after compression). A
first post-order pass performs unite: when at least two nodes of the triple
{q, q1, q2} are free and carry a port, the children's ports are absorbed into
the parent. A second post-order pass performs split: a remaining node with
exactly one port replicates h as h|h. Lookup is LPM over the emitted rule set
followed by bit n+1 of the address selecting the port. Incremental updates
(announce/withdraw) touch at most 3 trie nodes each.

**Disclosed deviations.** None. The implementation is complete and covers
compression, lookup, and incremental updates.

## Baseline 3: HBLA (Ray et al., IEEE TC 2022)

**Paper mechanism.** Length-bucketed storage (LBSRT): per prefix length, a
two-level prefix table (PTP/PTS) plus NHPM pointer tables and a global
next-hop memory NHGM. Insertion probes multiple hash positions by priority and
never relocates existing prefixes. The architecture has zero false positives
and a near-zero false-negative rate.

**Disclosed deviations.** (1) The six fixed XOR bit patterns of the paper's
Algorithm 1 are linearly dependent over GF(2) (H6 = H1^H3) and reach a 36% PTP
failure rate on real BGP tables, and the paper never defines the 7th/8th hash
function; we therefore use same-family XOR folding with a deterministic,
seeded rotation salt, which restores the system false-negative rate to the
1e-4 magnitude reported by the paper. The architecture and all memory formulas
are unchanged. (2) HBLA has false negatives by design (3 of 532,766 prefixes
and 34 of 848,022 prefixes fail to insert on our two tables), so it cannot
host a complete real FIB; our scheme is lossless by construction.

## Baseline 4: ORTC (Draves et al., IEEE INFOCOM 1999)

**Paper mechanism.** Offline optimal aggregation in three passes: leaf-push
normalization, a bottom-up computation of the usable next-hop set of every
node (intersection when non-empty, otherwise union), and a top-down pass in
which a node either inherits its parent's chosen hop or selects one from its
own set and emits an entry.

**Disclosed deviations.** Two implementations are provided. `ORTC.py` is an
interactive demonstration version limited to address width at most 18; all
full-table compression numbers are produced by `ortc_full.py`, which runs the
same three passes on a sparse trie that materializes only nodes on real prefix
paths. A missing subtree contributes the singleton set {lpm(u)} in pass 2 and
emits one entry at depth dep(u)+1 in pass 3 only when chosen(u) differs from
lpm(u); this is semantically equivalent to the fully expanded tree.

## Baseline 5: Weighted NSFIB (Li et al., IEEE TNSM 2022)

**Paper mechanism.** Generalized strict-partial-order next hops (GSPO, with
the strict partial order guaranteeing loop freedom), aggregation-unit dynamic
programming on the radix tree, local path stretch bounded by StrL (Eq. (1)),
and online updates (Algorithm 4).

**Disclosed deviations.** (1) The merge test in line 8 of Algorithm 3 follows
the paper's prose semantics (merge when G_x(c) equals the subtree optimum)
rather than the literal x = y test, which would paradoxically produce more
aggregation units for larger candidate sets. (2) The `path_metric="bfs"`
option reproduces the BFS pseudo-code of Algorithm 2 literally (not a shortest
path; a conservative estimate) and is used only for comparison. (3) When the
table spans several top-level prefix trees, the global allocation of the
capacity U is extended with a multiple-choice knapsack; the paper assumes a
single tree.

## Baseline 6: HBS (Jiang et al., IEEE/ACM ToN 2025)

**Paper mechanism.** One hash table per prefix length, searched by asymmetric
binary search (ABS) over the per-length prefix counts. Markers are projected
onto search-path nodes together with their origin nodes, and a precomputed
Heuristic Search Path (HSP, Algorithm 1) narrows the post-marker search to the
subtree containing the origins (Algorithm 2). The paper additionally proposes
tree rotation (Section VI, adapting to shifts of the prefix distribution) and
the Associated Marker List (AML, Section VII) for fast incremental updates.

**Disclosed deviations.** (1) Tree rotation is not implemented: the code is
the static version for a fixed prefix distribution (it identifies itself as
static_HBS), so the additional adaptive benefit of rotation is outside the
reproduced scope. (2) AML and the incremental-update interface are not
implemented: this baseline is used only for lookup-speed comparison. (3) The
best matching prefix is precomputed and stored with each marker as in the
paper, but when the HSP budget (16 paths) is exhausted the search degrades to
an ABS right-subtree traversal.

## Note

Input tables use the uniform format `a.b.c.d/len<TAB>nexthop`; consistent with their reference
papers, US, HBLA, and the plain-trie reference support IPv4 tables.
