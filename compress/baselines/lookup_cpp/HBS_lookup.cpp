#include <algorithm>
#include <array>
#include <bitset>
#include <chrono>
#include <cstdint>
#include <iomanip>
#include <iostream>
#include <stdexcept>
#include <type_traits>
#include <unordered_map>
#include <vector>

using IPv6 = unsigned __int128;
using Clock = std::chrono::steady_clock;
using Path = std::vector<uint8_t>;
#ifndef HBS_BENCHMARK_ROUNDS
#define HBS_BENCHMARK_ROUNDS 7
#endif
constexpr int rounds = HBS_BENCHMARK_ROUNDS;
static_assert(rounds > 0);
#ifdef HBS_BENCHMARK_MATCH_ONLY
constexpr bool count_timed_probes = false;
#else
constexpr bool count_timed_probes = true;
#endif

struct AddressHash {
    size_t operator()(uint32_t address) const { return address; }

    size_t operator()(IPv6 address) const {
        uint64_t high = address >> 64;
        uint64_t low = address;
        return high ^ (low + 0x9e3779b97f4a7c15ULL + (high << 6) + (high >> 2));
    }
};

template<class Address>
class PrefixSearch {
    static constexpr int width = sizeof(Address) * 8;

    struct Entry {
        int fallback;
        size_t path_id = 0;
    };

    struct Node {
        std::unordered_map<Address, Entry, AddressHash> table;
        int left = -1;
        int right = -1;
        Path abs_right;
    };

    std::array<Node, width + 1> nodes;
    std::vector<int> lengths;
    Path initial;
    std::vector<Path> paths{Path{}};

    static Address key(Address address, int length) {
        return length == 0 ? 0 : address >> (width - length);
    }

    int build_tree(size_t begin, size_t end) {
        if (begin == end) return -1;
        size_t index = begin;
        for (size_t i = begin + 1; i < end; ++i) {
            if (nodes[lengths[i]].table.size() > nodes[lengths[index]].table.size()) index = i;
        }
        int length = lengths[index];
        Node& node = nodes[length];
        node.left = build_tree(begin, index);
        node.right = build_tree(index + 1, end);
        node.abs_right = left_path(node.right);
        return length;
    }

    Path left_path(int node) const {
        Path result;
        for (; node != -1; node = nodes[node].left) result.push_back(node);
        return result;
    }

    Path heuristic_path(int node, const std::bitset<width + 1>& origins) const {
        int shortest = 0;
        while (!origins[shortest]) ++shortest;
        int longest = width;
        Path result;
        while (longest >= shortest) {
            while (!origins[longest]) --longest;
            while (node < shortest || node > longest) {
                node = node < shortest ? nodes[node].right : nodes[node].left;
            }
            result.push_back(node);
            longest = node - 1;
            node = nodes[node].left;
        }
        return result;
    }

public:
    explicit PrefixSearch(const std::vector<std::pair<Address, uint8_t>>& prefixes) {
        std::array<size_t, width + 1> counts{};
        for (const auto& [address, length] : prefixes) ++counts.at(length);
        for (int length = 0; length <= width; ++length) {
            if (counts[length] == 0) continue;
            lengths.push_back(length);
            nodes[length].table.reserve(counts[length]);
        }
        for (const auto& [address, length] : prefixes) {
            nodes[length].table.emplace(key(address, length), Entry{length});
        }
        int root = build_tree(0, lengths.size());
        initial = left_path(root);

        std::array<std::unordered_map<Address, std::bitset<width + 1>, AddressHash>, width + 1> markers;
        for (const auto& [address, length] : prefixes) {
            int node = root;
            while (node != length) {
                if (node < length) {
                    markers[node][key(address, node)].set(length);
                    node = nodes[node].right;
                } else {
                    node = nodes[node].left;
                }
            }
        }
        for (int length : lengths) {
            auto& table = nodes[length].table;
            for (const auto& [marker, origins] : markers[length]) {
                Address address = length == 0 ? 0 : marker << (width - length);
                int fallback = reference(address, length);
                table.insert_or_assign(marker, Entry{fallback, paths.size()});
                paths.push_back(heuristic_path(nodes[length].right, origins));
            }
        }
    }

    int reference(Address address, int upper = width) const {
        for (auto it = lengths.rbegin(); it != lengths.rend(); ++it) {
            int length = *it;
            if (length > upper) continue;
            const auto& table = nodes[length].table;
            auto match = table.find(key(address, length));
            if (match != table.end() && match->second.fallback == length) return length;
        }
        return -1;
    }

    template<bool heuristic, bool count_probes = false>
    std::pair<int, int> lookup(Address address) const {
        int best = -1;
        int probes = 0;
        const Path* path = &initial;
        while (path != nullptr) {
            const Path* next = nullptr;
            for (int length : *path) {
                if constexpr (count_probes) ++probes;
                const Node& node = nodes[length];
                auto hit = node.table.find(key(address, length));
                if (hit == node.table.end()) continue;
                const Entry& entry = hit->second;
                best = std::max(best, entry.fallback);
                if (entry.path_id != 0) {
                    next = heuristic ? &paths[entry.path_id] : &node.abs_right;
                }
                break;
            }
            path = next;
        }
        return {best, probes};
    }

    size_t marker_count() const { return paths.size() - 1; }
};

// The runner writes fixed-width little-endian integers on an x86-64 host.
template<class Value>
Value read_value() {
    Value value{};
    if (!std::cin.read(reinterpret_cast<char*>(&value), sizeof(value))) {
        throw std::runtime_error("Truncated benchmark input");
    }
    return value;
}

struct Sample {
    double seconds;
    uint64_t probes;
    uint64_t checksum;
};

template<bool heuristic, class Address>
Sample measure(const PrefixSearch<Address>& search, const std::vector<Address>& queries) {
    auto start = Clock::now();
    uint64_t probes = 0;
    uint64_t checksum = 0;
    for (Address address : queries) {
        auto [length, count] = search.template lookup<heuristic, count_timed_probes>(address);
        probes += count;
        checksum += length + 1;
    }
    return {std::chrono::duration<double>(Clock::now() - start).count(), probes, checksum};
}

void write_samples(const std::array<Sample, rounds>& samples, uint32_t count) {
    std::array<double, rounds> times{};
    std::cout << "{\"seconds_by_round\":[";
    for (int i = 0; i < rounds; ++i) {
        if (i != 0) std::cout << ',';
        times[i] = samples[i].seconds;
        std::cout << times[i];
        if (samples[i].probes != samples[0].probes || samples[i].checksum != samples[0].checksum) {
            throw std::runtime_error("Inconsistent results across timing rounds");
        }
    }
    std::sort(times.begin(), times.end());
    double median = (times[(rounds - 1) / 2] + times[rounds / 2]) / 2.0;
    std::cout << "],\"median_lookups_per_second\":" << count / median;
    if constexpr (count_timed_probes) {
        std::cout << ",\"mean_hash_probes\":" << static_cast<double>(samples[0].probes) / count;
    }
    std::cout << ",\"match_checksum\":" << samples[0].checksum << '}';
}

template<class Address>
void benchmark() {
    auto prefix_count = read_value<uint32_t>();
    auto validation_count = read_value<uint32_t>();
    auto timed_count = read_value<uint32_t>();
    if (!prefix_count || !validation_count || !timed_count) {
        throw std::runtime_error("Empty benchmark input");
    }
    std::vector<std::pair<Address, uint8_t>> prefixes;
    prefixes.reserve(prefix_count);
    for (uint32_t i = 0; i < prefix_count; ++i) {
        auto address = read_value<Address>();
        auto length = read_value<uint8_t>();
        prefixes.emplace_back(address, length);
    }
    std::vector<Address> validation(validation_count);
    for (Address& address : validation) address = read_value<Address>();
    std::vector<Address> queries(timed_count);
    for (Address& address : queries) address = read_value<Address>();

    auto start = Clock::now();
    PrefixSearch<Address> search(prefixes);
    double build_seconds = std::chrono::duration<double>(Clock::now() - start).count();
    for (Address address : validation) {
        int expected = search.reference(address);
        if (search.template lookup<false>(address).first != expected ||
            search.template lookup<true>(address).first != expected) {
            throw std::runtime_error("Lookup differs from longest-prefix reference");
        }
    }
    std::array<Sample, rounds> abs{}, hbs{};
    for (int i = 0; i < rounds; ++i) {
        if (i % 2 == 0) {
            abs[i] = measure<false>(search, queries);
            hbs[i] = measure<true>(search, queries);
        } else {
            hbs[i] = measure<true>(search, queries);
            abs[i] = measure<false>(search, queries);
        }
        if (abs[i].checksum != hbs[i].checksum) throw std::runtime_error("Mismatched timed results");
    }
    std::cout << std::setprecision(12) << "{\"prefixes\":" << prefix_count
              << ",\"markers\":" << search.marker_count()
              << ",\"build_seconds\":" << build_seconds
              << ",\"validated_queries\":" << validation_count
              << ",\"timed_queries_per_round\":" << timed_count << ",\"ABS\":";
    write_samples(abs, timed_count);
    std::cout << ",\"static_HBS\":";
    write_samples(hbs, timed_count);
    std::cout << "}\n";
}

int main() {
    std::ios::sync_with_stdio(false);
    std::cin.tie(nullptr);
    try {
        auto family = read_value<uint8_t>();
        if (family == 4) benchmark<uint32_t>();
        else if (family == 6) benchmark<IPv6>();
        else throw std::runtime_error("Unknown IP address family");
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
