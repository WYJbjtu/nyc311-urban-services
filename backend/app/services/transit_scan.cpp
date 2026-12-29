// Reverse, round-based timetable profiles. No geocoding, SQL, or network I/O.
// The offline builder emits four immutable little-endian int32 arrays. Run as
// a short-lived, timeout-isolated process with a numeric query on stdin.
#include <algorithm>
#include <cstdint>
#include <fcntl.h>
#include <iostream>
#include <map>
#include <stdexcept>
#include <sys/mman.h>
#include <sys/stat.h>
#include <tuple>
#include <unistd.h>
#include <vector>

using namespace std;
static_assert(sizeof(int) == 4);

template<class T> struct Array {
    int size;
    const T* data = nullptr;
    explicit Array(const char* file) {
        int fd = open(file, O_RDONLY | O_NOFOLLOW);
        struct stat stat{};
        if (fd < 0 || fstat(fd, &stat) || !S_ISREG(stat.st_mode) ||
            stat.st_size % sizeof(T) || stat.st_size > INT32_MAX)
            throw runtime_error("bad index");
        size = stat.st_size / sizeof(T);
        if (size) {
            data = static_cast<const T*>(mmap(nullptr, stat.st_size, PROT_READ, MAP_PRIVATE, fd, 0));
            if (data == MAP_FAILED) throw runtime_error("index unavailable");
        }
        close(fd);
    }
    const T& operator[](int i) const {
        if (i < 0 || i >= size) throw runtime_error("bad offset");
        return data[i];
    }
};

struct Call { int stop, arr, dep, flags, seq; };
struct Trip { int service, mode, begin, end, route, shift; };
struct Link { int from, to, walk, minimum; };
struct Timed { int stop, from_trip, to_trip; };
struct Run { int trip, offset; };
struct Ride { int trip, offset, board, alight, next; };

// 'ready' is the latest arrival at this stop that still catches this service.
// Cost excludes waiting before the first ride: all candidates share a start.
struct Option {
    int ready, finish, walk, ride;
    auto cost(int penalty) const { return pair{finish + penalty * walk, walk}; }
    Option via(int seconds, int minimum) const {
        return {ready - minimum, finish, walk + seconds, ride};
    }
};
using Profile = vector<Option>;
using Group = vector<Profile>;
constexpr int INF = 100000000;
constexpr Option NONE{-1, INF, 0, -1};

// Keep the Pareto frontier of departure and arrival cost. For an arrival t,
// lower_bound(t) now answers "best catchable journey" with no timetable guess.
static void compress(Profile& items, int penalty) {
    sort(items.begin(), items.end(), [=](const Option& a, const Option& b) {
        if (a.ready != b.ready) return a.ready > b.ready;
        return a.cost(penalty) < b.cost(penalty);
    });
    int count = 0;
    for (auto x : items) {
        if (count && items[count-1].cost(penalty) <= x.cost(penalty)) continue;
        if (!count || x.ready != items[count-1].ready) ++count;
        items[count-1] = x;
    }
    items.resize(count);
    reverse(items.begin(), items.end());
}

static Option best(const Profile& p, int at) {
    auto it = lower_bound(p.begin(), p.end(), at,
                          [](const Option& x, int t) { return x.ready < t; });
    return it == p.end() ? NONE : *it;
}

static int read_int() {
    int n;
    if (!(cin >> n)) throw runtime_error("bad query");
    return n;
}

int main() try {
    ios::sync_with_stdio(false);
    cin.tie(nullptr);
    const Array<Call> calls("calls");
    const Array<Trip> trips("trips");
    const Array<Link> links("links");
    const Array<Timed> timed("timed");
    const int stops = read_int(), modes = read_int(), rounds = read_int(), penalty = read_int();
    const int samples = read_int(), alternatives = read_int(), horizon = read_int();
    vector<vector<int>> offsets(read_int());
    for (auto& service : offsets)
        for (int n = read_int(); n > 0; --n) service.push_back(read_int());
    vector<int> exit_walk(stops, INF);
    for (int n = read_int(); n > 0; --n) {
        int stop = read_int();
        exit_walk.at(stop) = read_int();
    }
    vector<vector<pair<int,int>>> access(read_int());
    for (auto& origin : access)
        for (int n = read_int(); n > 0; --n) {
            int stop = read_int(), duration = read_int();
            origin.emplace_back(stop, duration);
        }
    vector<Run> runs;
    int cutoff = horizon + (samples - 1) * 900;
    for (int i=0; i<trips.size; ++i) {
        const auto& t = trips[i];
        if (!(t.mode & modes)) continue;
        for (int shift : offsets.at(t.service)) {
            int offset = shift + t.shift;
            if (calls[t.begin].dep + offset > cutoff || calls[t.end-1].arr + offset < 0) continue;
            runs.push_back({i, offset});
        }
    }

    vector<Ride> rides;
    Group transfers(stops);
    // More-specific published, timed rail connections bypass the generic buffer
    // only for the exact stop and trip pair. They can never depart in the past.
    map<pair<int,int>,Profile> guaranteed;
    vector<bool> has_timed(stops);
    for (int r=1; r<=rounds; ++r) {
        Group board(stops);
        for (auto [id, offset] : runs) {
            const auto& trip = trips[id];
            Option tail = NONE;
            int alight = -1;
            for (int i=trip.end-1; i>=trip.begin; --i) {
                const auto& c = calls[i];
                int arrival = c.arr + offset, depart = c.dep + offset;
                if (depart < 0) break;
                if (arrival > cutoff) continue;
                // Process boarding BEFORE alighting so no zero-stop rides arise.
                if ((c.flags & 1) && alight >= 0) {
                    int node = int(rides.size());
                    rides.push_back({id, offset, i, alight, tail.ride});
                    board.at(c.stop).push_back({depart, tail.finish, tail.walk, node});
                }
                if (!(c.flags & 2) || arrival < 0) continue;
                int walk = exit_walk.at(c.stop);
                Option suffix = r == 1 ? Option{arrival, arrival + walk, walk, -1}
                                       : best(transfers.at(c.stop), arrival);
                if (r > 1 && has_timed.at(c.stop)) {
                    auto it = guaranteed.find({c.stop, id});
                    if (it != guaranteed.end()) {
                        Option specific = best(it->second, arrival);
                        if (specific.cost(penalty) < suffix.cost(penalty)) suffix = specific;
                    }
                }
                if (suffix.finish <= cutoff && suffix.cost(penalty) < tail.cost(penalty)) {
                    tail = suffix;
                    alight = i;
                }
            }
        }
        // Resolve every origin and requested departure against this same round.
        // Keep a second departure / different first route for interactive planning.
        for (size_t a=0; a<access.size(); ++a) {
            for (int s=0; s<samples; ++s) {
                int start = 900*s;
                Profile found;
                Option choice = NONE;
                for (auto [stop, walk] : access[a]) {
                    for (auto p : board.at(stop)) {
                        if (p.ready < start+walk || p.finish > start+horizon) continue;
                        p = p.via(walk,walk);
                        if (alternatives) found.push_back(p);
                        else if (p.cost(penalty) < choice.cost(penalty)) choice = p;
                    }
                }
                if (!alternatives && choice.ride >= 0) found.push_back(choice);
                stable_sort(found.begin(), found.end(), [=](auto x, auto y) {
                    if (x.cost(penalty) != y.cost(penalty)) return x.cost(penalty) < y.cost(penalty);
                    return x.ready > y.ready;
                });
                map<int,int> per_route;
                for (auto x : found) {
                    int route = trips[rides.at(x.ride).trip].route;
                    if (++per_route[route] > 3) continue;
                    cout << a << ' ' << s << ' ' << x.finish << ' ' << x.walk;
                    for (int k=x.ride; k>=0; k=rides.at(k).next) {
                        auto leg = rides.at(k);
                        cout << ' ' << leg.trip << ' ' << leg.offset << ' ' << leg.board
                             << ' ' << leg.alight;
                    }
                    cout << '\n';
                }
            }
        }
        if (r == rounds || rides.empty()) break;
        guaranteed.clear();
        for (int i=0; i<timed.size; ++i) {
            auto [stop, from, to] = timed[i];
            for (auto option : board.at(stop)) {
                if (rides.at(option.ride).trip == to) {
                    guaranteed[{stop, from}].push_back(option);
                    has_timed.at(stop) = true;
                }
            }
        }
        for (auto& entry : guaranteed) compress(entry.second, penalty);
        for (auto& profile : board) compress(profile, penalty);
        transfers = Group(stops);
        for (int i=0; i<links.size; ++i) {
            auto [from, to, walk, minimum] = links[i];
            for (auto p : board.at(to)) {
                if (p.ready >= minimum) transfers.at(from).push_back(p.via(walk, minimum));
            }
        }
        for (auto& profile : transfers) compress(profile, penalty);
    }
    return 0;
} catch (const exception&) {
    return 2;
}
