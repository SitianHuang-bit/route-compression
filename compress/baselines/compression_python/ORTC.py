"""ORTC (Optimal Routing Table Constructor) - interactive reference implementation.

Run without arguments to enter keyboard input mode: separate "prefix nexthop"
pairs with spaces on a line, multiple lines allowed, then press Enter once more
(an empty line) to submit. Also supports --demo for the built-in cases and
-f to read a table from a file.

Three passes:
  1 normalization (expand to a full binary trie; a missing child inherits the
    nearest ancestor)
  2 bottom-up computation of the usable next-hop set S(N): take the
    intersection when non-empty, otherwise the union
  3 top-down selection: if the parent's chosen hop is in the child's set the
    child emits no entry; otherwise the child picks one and writes an entry

NOTE: this interactive version materializes the full tree with 2^(W+1) nodes
and is limited to W <= 18. For full-table (W = 32/128) experiments use
ortc_full.py, the sparse-trie implementation in this repository.
"""

import argparse
import re
import sys
import unicodedata

DROP = "<drop>"

SEP_RE = re.compile(r"→|->|=>|=|\||,")
DROP_WORDS = {"-", "--", "drop", "null0", "null", "blackhole"}
DEFAULT_WORDS = {"", "*", "/", "default", "0/0", "/0"}

SAMPLE = [("", "1"), ("00", "2"), ("10", "2"), ("11", "3")]

HINT = """
============================================================
  ORTC interactive playground - type a forwarding table and
  see how small it can be compressed
------------------------------------------------------------
  One route = "prefix  nexthop"; several pairs may share a line,
  separated by spaces:
      prefix  nexthop  prefix  nexthop  ...
    prefix    a binary string; three equivalent forms:  00* = 00/2 = 00
              write * or default for the default route
    nexthop   any string (1, eth0, 10.0.0.1 all work)
              write - or drop for null0 (the range is unreachable)
------------------------------------------------------------
  You may split the table across lines; **press Enter once more
  (an empty line) to finish input** and start the computation.
  ? show this hint again      sample load the example      q quit
  The width defaults to max(4, longest prefix); override with
      python ortc.py -w 8
------------------------------------------------------------
  Example input (press Enter once more after typing):
      * 1  00* 2  10* 2  11* 3
============================================================"""


# ---------------------------------------------------------------- core algorithm

def idx(p):
    i = 1
    for b in p:
        i = i * 2 + int(b)
    return i


def build(fib, W):
    """exact[i] = the prefix's own hop (None if the prefix does not exist); lpm[i] = longest-prefix-match result."""
    N = 1 << (W + 1)
    exact = [None] * N
    for p, h in fib.items():
        exact[idx(p)] = DROP if h == DROP else h
    lpm = [None] * N
    lpm[1] = exact[1]
    for i in range(2, N):
        lpm[i] = exact[i] if exact[i] is not None else lpm[i // 2]
    for i in range(1, N):
        if lpm[i] is None:
            lpm[i] = DROP
    return exact, lpm


def ortc(fib, W):
    exact, lpm = build(fib, W)
    N = 1 << (W + 1)
    leaf = 1 << W

    prev = [None] * N
    for i in range(N - 1, 0, -1):
        if i >= leaf:
            prev[i] = frozenset([lpm[i]])
        else:
            a, b = prev[2 * i], prev[2 * i + 1]
            inter = a & b
            prev[i] = inter if inter else (a | b)

    def pick(i):
        own = exact[i]
        if own is not None and own in prev[i]:
            return own
        if DROP in prev[i]:
            return DROP
        return sorted(prev[i], key=str)[0]

    chosen = [None] * N
    entries = {}
    for i in range(1, N):
        if i == 1:
            # The root has no ancestor, so "emitting no default entry" is itself
            # a legal choice: uncovered addresses are dropped anyway. Hence DROP
            # is preferred whenever it lies in S(root). Emitting a default route
            # instead would force descendants to add entries that restore their
            # original values, only increasing the total (an exhaustive lower-
            # bound comparison shows it costs exactly one more entry).
            chosen[i] = DROP if DROP in prev[i] else pick(i)
            if chosen[i] != DROP:
                entries[label_of_idx(i)] = chosen[i]
            continue
        if chosen[i // 2] in prev[i]:
            chosen[i] = chosen[i // 2]          # inherit the parent value; emit no entry
            continue
        chosen[i] = pick(i)
        entries[label_of_idx(i)] = chosen[i]
    return entries, prev


def label_of_idx(i):
    return bin(i)[3:]


def verify(before, after, W):
    _, lb = build(before, W)
    _, la = build(after, W)
    for i in range(1 << W, 1 << (W + 1)):
        if lb[i] != la[i]:
            return False
    return True


# ---------------------------------------------------------------- input parsing

def norm_prefix(tok):
    t = tok.strip()
    if t in DEFAULT_WORDS:
        return ""
    bits = t
    if "/" in t:
        bits, _, ln = t.partition("/")
        bits = bits.strip()
        ln = ln.strip()
        if not ln.isdigit():
            raise ValueError("prefix %s has a non-numeric mask; write /2 or simply 00*" % t)
        if int(ln) != len(bits.rstrip("*")):
            raise ValueError("prefix %s does not match /%s" % (t, ln))
    if bits.endswith("*"):
        bits = bits[:-1]
    if not bits:
        return ""
    bad = [c for c in bits if c not in "01"]
    if bad:
        raise ValueError("prefixes may only contain 0/1, saw %r (e.g. 00* or 000/3)" % "".join(bad))
    return bits


def parse_tokens(line):
    """Split one line of text into "prefix nexthop" pairs.

    A line is a table: entries are separated by whitespace only, and Enter
    merely submits. The legacy separators -> / => / = / , / | are still
    tolerated so older text can be pasted directly.
    """
    s = line.split("#", 1)[0].strip()
    if not s:
        return []
    s = SEP_RE.sub(" ", s)
    toks = s.split()
    if len(toks) % 2:
        raise ValueError(
            "this line has %d tokens that do not pair up; the format is 'prefix nexthop prefix nexthop ...'" % len(toks))
    pairs = []
    for i in range(0, len(toks), 2):
        h_tok = toks[i + 1]
        pairs.append((norm_prefix(toks[i]), DROP if h_tok in DROP_WORDS else h_tok))
    return pairs


def parse_line(line):
    """A single route (kept for legacy callers)."""
    pairs = parse_tokens(line)
    if len(pairs) != 1:
        raise ValueError("this line should contain exactly one 'prefix nexthop' pair")
    return pairs[0]


def read_table():
    """Read a table: multiple lines allowed, entries space-separated; an empty
    line (a second Enter) submits.

    Returns a dict; None means quit.
    """
    print(HINT)
    fib = {}
    clashes = []
    while True:
        try:
            raw = input("  > ")
        except EOFError:
            print()
            break
        s = raw.strip()
        low = s.lower()
        if s == "?" or low in ("help", "h"):
            print(HINT)
            continue
        if low in ("sample", "demo"):
            print("  sample table loaded (4 entries): * 1  00* 2  10* 2  11* 3")
            return dict(SAMPLE)
        if low in ("q", "quit", "exit"):
            return None
        if not s:
            if fib:
                break                       # empty line = input finished; go compute
            print("  (nothing entered yet. Example: * 1  00* 2  10* 2  11* 3, "
                  "then press Enter once more)")
            continue
        try:
            pairs = parse_tokens(s)
        except ValueError as e:
            print("  [skipped] %s" % e)
            continue
        for p, h in pairs:
            if p in fib and fib[p] != h:
                clashes.append((p, fib[p], h))
            fib[p] = h
    for p, old, new in clashes:
        print("  [note] prefix %s appeared twice; the later hop %s overrides %s" % (disp(p), new, old))
    return fib or None


# ---------------------------------------------------------------- output

def disp(p):
    return (p + "*") if p else "*"


def disp_hop(h):
    return "null0" if h == DROP else h


def _width(s):
    """Display width: East-Asian wide characters occupy two columns, so plain
    %-10s padding would misalign non-ASCII next hops."""
    return sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in s)


def _pad(s, n):
    return s + " " * max(1, n - _width(s))


def show_table(title, fib, W):
    rows = sorted(fib.items(), key=lambda kv: (len(kv[0]), kv[0]))
    print("  %s: %d entries" % (title, len(rows)))
    for p, h in rows:
        print("      %s->  %s/%d" % (_pad(disp(p), 8), _pad(disp_hop(h), 10), len(p)))


def show_addresses(before, after, W):
    _, lb = build(before, W)
    _, la = build(after, W)
    leaf = 1 << W
    print("  per-address comparison (%d addresses; format: address  before -> after):" % leaf)
    per_row = 4
    for start in range(0, leaf, per_row):
        cells = []
        for k in range(per_row):
            i = start + k
            if i >= leaf:
                break
            addr = format(i, "0%db" % W)
            cells.append("%s %s->%s" % (addr, disp_hop(lb[leaf + i]), disp_hop(la[leaf + i])))
        print("      " + "".join(_pad(c, 20) for c in cells))


def evaluate(fib, W=None):
    if not fib:
        print("  [error] the table is empty; nothing to compress")
        return
    maxlen = max(len(p) for p in fib)
    if W is None:
        W = max(4, maxlen)
    if W < maxlen:
        print("  [error] width %d is smaller than the longest prefix %d; increase -w" % (W, maxlen))
        return
    if W > 18:
        print("  [error] width is capped at 18 (=262144 addresses) in this interactive version, got %d" % W)
        return

    out, _ = ortc(fib, W)
    ok = verify(fib, out, W)

    print("\n" + "-" * 60)
    print("  address width W = %d  ->  %d addresses in total" % (W, 1 << W))
    print("-" * 60)
    show_table("before", fib, W)
    print("  " + "-" * 56)
    show_table("after", out, W)
    print("-" * 60)

    n0, n1 = len(fib), len(out)
    delta = n0 - n1
    pct = 100.0 * delta / n0
    print("  result: %d -> %d entries, %s %.0f%%" % (
        n0, n1, ("down" if delta >= 0 else "up"), abs(pct)))
    print("  verification: all %d addresses compared; forwarding behaviour %s" % (
        1 << W, "identical" if ok else "DIFFERS (bug!)"))

    if W <= 4:
        print()
        show_addresses(fib, out, W)
    print("-" * 60)


# ---------------------------------------------------------------- entry point

CASES = [
    ("A sibling-same-hop", {"00": 1, "01": 1}),
    ("B absorb-with-hole", {"00": 1, "01": 1, "10": 2}),
    ("C interleaved", {"00": 1, "01": 2, "10": 1, "11": 2}),
    ("D uniform-table", {"00": 5, "01": 5, "10": 5, "11": 5}),
    ("E worst-four-color", {"00": 1, "01": 2, "10": 3, "11": 4}),
    ("F uneven-depth", {"": 1, "000": 3, "001": 3, "01": 2, "10": 4, "110": 4, "111": 4}),
    ("G large-example", {"": 1, "000": 2, "001": 1, "010": 3, "011": 3,
                "100": 1, "101": 4, "110": 4, "1110": 1, "1111": 2}),
    ("H default-rewrite", {"": 1, "00": 2, "10": 2, "11": 3}),
    ("I no-default-route", {"00": 1, "01": 2, "11": 3}),
    ("J ten-prefix-check", {"0000": "6", "0001": "2", "001": "2", "010": "3",
                   "011": "3", "100": "5", "1000": "5", "101": "5",
                   "110": "1", "111": "4"}),
]


def run_demo():
    print("built-in cases (width 4)")
    print("=" * 60)
    for name, fib in CASES:
        out, _ = ortc(fib, 4)
        ok = verify(fib, out, 4)
        print("%-20s %2d -> %-2d  %5s  %s" % (
            name, len(fib), len(out),
            "%d%%" % round(100 * (1 - len(out) / len(fib))),
            "ok" if ok else "BROKEN"))
        print("  before: " + "  ".join("%s->%s" % (disp(p), disp_hop(h)) for p, h in
                                  sorted(fib.items(), key=lambda kv: (len(kv[0]), kv[0]))))
        print("  after:  " + "  ".join("%s->%s" % (disp(p), disp_hop(h)) for p, h in
                                  sorted(out.items(), key=lambda kv: (len(kv[0]), kv[0]))))


def _decode(raw):
    """Try UTF-8 (with BOM) then GB18030.

    Manually saved .txt files on Windows are often GBK, and a UTF-8 BOM would
    otherwise survive strip() as \\ufeff, making the first prefix look illegal
    and silently dropping the line (this is how a default route disappears).
    """
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    raise ValueError("unrecognized file encoding (neither UTF-8 nor GBK works)")


def read_file(path):
    with open(path, "rb") as f:
        raw = f.read()
    text, enc = _decode(raw)
    if enc != "utf-8-sig":
        print("  [note] file decoded as %s (not UTF-8)" % enc)

    fib, clashes = {}, []
    for n, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        try:
            pairs = parse_tokens(s)      # several pairs per line or one pair per line both work
        except ValueError as e:
            print("  [line %d skipped] %s" % (n, e))
            continue
        for p, h in pairs:
            if p in fib and fib[p] != h:
                clashes.append((n, p, fib[p], h))
            fib[p] = h
    if clashes:
        print("  [note] %d duplicate prefixes; later occurrences win (first 5 shown):" % len(clashes))
        for n, p, old, new in clashes[:5]:
            print("      line %d  %s: %s -> %s" % (n, disp(p), disp_hop(old), disp_hop(new)))
    return fib


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    ap = argparse.ArgumentParser(description="ORTC interactive playground")
    ap.add_argument("table", nargs="?", help="routing-table file (same as -f)")
    ap.add_argument("--demo", action="store_true", help="run the built-in cases")
    ap.add_argument("-f", "--file", help="read the table from a file (one 'prefix nexthop' pair per line)")
    ap.add_argument("-w", "--width", type=int, default=None, help="force the address width")
    args = ap.parse_args()

    if args.demo:
        run_demo()
        return

    path = args.file or args.table
    if path:
        if path.lower().endswith(".py"):
            print("This file is Python source code, not a routing table.")
            print("Save the 'prefix -> nexthop' lines as a .txt file, then: python ortc.py table.txt")
            return
        try:
            fib = read_file(path)
        except (OSError, ValueError) as e:
            print("cannot read this file: %s" % e)
            return
        if not fib:
            print("no usable routes in the file.")
            return
        evaluate(fib, args.width)
        return

    print("ORTC interactive playground (--demo for built-in cases, -f table.txt to read a file)")
    while True:
        fib = read_table()
        if fib is None:
            print("  bye.")
            break
        evaluate(fib, args.width)
        try:
            again = input("\n  another table? (y to continue / Enter to quit) ").strip().lower()
        except EOFError:
            break
        if again not in ("y", "yes"):
            print("  bye.")
            break


if __name__ == "__main__":
    main()
