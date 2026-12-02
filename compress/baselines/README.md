# Baseline Implementations for FIB Aggregation / Lookup Experiments

This repository collects the baseline implementations used in the experiments
of *Location-Based Prefix Aggregation in Satellite-Ground Networks*. Every
implementation is written to be mechanism-faithful to its reference paper; all
simplifications and deviations are disclosed in `BASELINES.md`.

## Layout

```
compression_python/        compression-ratio experiments (Python 3, stdlib only)
  HIMS.py                  HIMS (Bienkowski et al., IEEE/ACM ToN 2018), snapshot mode
  NSFIB.py                 Weighted NSFIB (Li et al., IEEE TNSM 2022)
  ORTC.py                  ORTC (Draves et al., INFOCOM 1999), interactive demo, width <= 18
  US_compress.py           US (Zhang et al., Computer Networks 2016), compression
  HBLA_compress.py         HBLA (Ray et al., IEEE TC), memory & false-negative accounting
lookup_cpp/                lookup-speed experiments (C++17)
  HBS_lookup.cpp           HBS static lookup core (Jiang et al., IEEE/ACM ToN 2025)
  US_lookup.cpp            US full implementation (compress / lookup / incremental update)
  HBLA_lookup.cpp          HBLA full implementation (build / lookup / memory)
  trie_lookup.cpp          plain unibit trie LPM throughput baseline
```

## Input format

All tools read a plain-text FIB file, one rule per line:

```
a.b.c.d/len<TAB>nexthop
```


## Quick start

Compression ratio (Python):

```bash
python3 compression_python/HIMS.py snapshot data/fib.txt
python3 compression_python/NSFIB.py            # see file header for options
python3 compression_python/ortc_full.py data/fib.txt
python3 compression_python/us_compress.py data/fib.txt
python3 compression_python/hbla_compress.py data/fib.txt 8
python3 compression_python/trie_compress.py data/fib.txt
```

Lookup speed (C++17):

```bash
g++ -O3 -std=c++17 -o trie_lookup lookup_cpp/trie_lookup.cpp
g++ -O3 -std=c++17 -o us          lookup_cpp/US.cpp
g++ -O3 -std=c++17 -o hbla        lookup_cpp/HBLA.cpp
g++ -O3 -std=c++17 -o hbs_lookup  lookup_cpp/hbs_lookup.cpp

./trie_lookup data/fib.txt 10000000 7     # queries per round, rounds
./hbs_lookup < benchmark_input            # binary protocol, see file header
```

See `BASELINES.md` for the mechanism-level checklist against each reference
paper and for the disclosed deviations of every baseline.
