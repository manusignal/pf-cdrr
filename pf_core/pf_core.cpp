// pf_core.cpp — Fast C++17 2.5D Negotiated-Congestion PathFinder & Cluster A*
//
// Clean-room, BSD-compatible routing planner built for PF-CDRR:
//   1. Global multi-layer PathFinder (McMurchie & Ebeling negotiated congestion)
//      producing globally de-congested multi-layer guide corridors + bottleneck-first
//      net ordering in ~0.2-1.5s for 100-1000+ pin boards.
//   2. Closed-loop engine-feedback history map: KiCad PNS/DRC failure sites
//      inject localized history penalties directly into the C++ grid.
//   3. Sub-millisecond multi-source / multi-target 2.5D cluster A* with
//      soft-obstacle blocker attribution for Stage 2/3 conflict-directed rip-up.

#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <limits>
#include <queue>
#include <tuple>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

namespace py = pybind11;

struct PadRec {
    double x, y, hw, hh;
    int net_code;
    int human_layer; // 0 = thru-hole (all layers), 1..L = single layer
    bool is_thru;
};

struct TrackRec {
    double x1, y1, x2, y2, half_w;
    int net_code;
    int human_layer;
};

struct ViaRec {
    double x, y, radius;
    int net_code;
};

struct EdgeSpec {
    int net_code;
    double x1, y1;
    std::vector<int> l1s;
    double x2, y2;
    std::vector<int> l2s;
};

struct AStarResult {
    bool found = false;
    std::vector<std::tuple<double, double, int>> waypoints;
    std::unordered_map<int, int> blockers;
    std::vector<std::tuple<double, double, int>> conflict_pts;
    double path_history = 0.0;
    int cell_count = 0;
};

struct DiffPairResult {
    bool found = false;
    std::vector<std::tuple<double, double, int>> centerline;
    std::vector<std::tuple<double, double, int>> waypoints_p;
    std::vector<std::tuple<double, double, int>> waypoints_n;
    double est_length_mm = 0.0;
};

struct PathFinderResult {
    std::vector<int> net_order;
    std::unordered_map<int, double> net_difficulty;
    // Per input edge index -> simplified waypoints [(x, y, human_layer), ...]
    std::vector<std::vector<std::tuple<double, double, int>>> edge_waypoints;
    int iters_run = 0;
    int initial_overused = 0;
    int final_overused = 0;
    double elapsed_ms = 0.0;
};

static inline double dist_pt_seg_sq(
    double px, double py, double x1, double y1, double x2, double y2) {
    double dx = x2 - x1;
    double dy = y2 - y1;
    double l2 = dx * dx + dy * dy;
    if (l2 <= 1e-12) {
        double ex = px - x1, ey = py - y1;
        return ex * ex + ey * ey;
    }
    double t = ((px - x1) * dx + (py - y1) * dy) / l2;
    if (t < 0.0) t = 0.0;
    else if (t > 1.0) t = 1.0;
    double cx = x1 + t * dx;
    double cy = y1 + t * dy;
    double ex = px - cx, ey = py - cy;
    return ex * ex + ey * ey;
}

class GridRouter {
public:
    double x0, y0, step;
    int nx, ny, nl, size2d, total_cells;
    double default_clearance, default_width, default_via_dia;

    // Static pad ownership per (layer, cell):
    //   0 = free, >0 = pad's net_code, -1 = keepout / NPTH / multiple-net conflict
    std::vector<int32_t> pad_net;
    // Via-blocking pad ownership per 2D cell (for thru-vias) and per (layer, cell) (for HDI blind/buried vias)
    std::vector<int32_t> via_pad_net;
    std::vector<int32_t> via_pad_layer;
    // 1 where a thru-hole pad sits (no via allowed even on same net)
    std::vector<uint8_t> via_tht;
    // Allowed via layer spans (0-indexed inclusive [la, lb]); default [(0, nl-1)] = through-via
    std::vector<std::pair<int, int>> via_spans;

    // Dynamic committed copper / PathFinder soft occupancy
    std::vector<int16_t> occ_count;
    std::vector<int32_t> occ_net;
    std::vector<float> history;

    // Reusable A* scratch buffers (O(1) generation stamp reset!)
    std::vector<float> g_score;
    std::vector<int32_t> parent;
    std::vector<uint32_t> seen_gen;
    uint32_t cur_gen = 1;

    // Reusable endpoint-clear stamp per 2D cell
    std::vector<uint32_t> clear_gen;
    uint32_t cur_clear_gen = 1;

    // Reusable target stamp per 3D cell
    std::vector<uint32_t> dst_gen;
    uint32_t cur_dst_gen = 1;

    GridRouter(double x0_, double y0_, double width_, double height_,
               int n_layers_, double step_mm_,
               double def_cl_, double def_tw_, double def_vd_)
        : x0(x0_), y0(y0_), step(step_mm_), nl(std::max(1, n_layers_)),
          default_clearance(def_cl_), default_width(def_tw_), default_via_dia(def_vd_) {
        nx = std::max(8, (int)std::ceil(width_ / step));
        ny = std::max(8, (int)std::ceil(height_ / step));
        size2d = nx * ny;
        total_cells = nl * size2d;

        pad_net.assign(total_cells, 0);
        via_pad_net.assign(size2d, 0);
        via_pad_layer.assign(total_cells, 0);
        via_tht.assign(size2d, 0);
        via_spans = {{0, nl - 1}};
        occ_count.assign(total_cells, 0);
        occ_net.assign(total_cells, 0);
        history.assign(total_cells, 0.0f);

        g_score.assign(total_cells, 0.0f);
        parent.assign(total_cells, -1);
        seen_gen.assign(total_cells, 0);
        clear_gen.assign(size2d, 0);
        dst_gen.assign(total_cells, 0);
    }

    inline int clamp_x(double x) const {
        int ix = (int)std::floor((x - x0) / step);
        return std::max(0, std::min(nx - 1, ix));
    }
    inline int clamp_y(double y) const {
        int iy = (int)std::floor((y - y0) / step);
        return std::max(0, std::min(ny - 1, iy));
    }
    inline double cell_x(int ix) const { return x0 + (ix + 0.5) * step; }
    inline double cell_y(int iy) const { return y0 + (iy + 0.5) * step; }

    inline void mark_pad_cell(int idx, int net_code) {
        int32_t cur = pad_net[idx];
        if (cur == 0) pad_net[idx] = net_code;
        else if (cur != net_code) pad_net[idx] = -1;
    }

    void set_via_spans(const std::vector<std::pair<int, int>>& spans_1based) {
        via_spans.clear();
        for (const auto& sp : spans_1based) {
            int a = std::max(0, std::min(nl - 1, std::min(sp.first, sp.second) - 1));
            int b = std::max(0, std::min(nl - 1, std::max(sp.first, sp.second) - 1));
            if (a < b) via_spans.emplace_back(a, b);
        }
        if (via_spans.empty()) via_spans.emplace_back(0, nl - 1);
    }

    bool can_span_via(int ix, int iy, int l_from, int l_to, int net_code, int extra_vr) const {
        int lo = std::min(l_from, l_to);
        int hi = std::max(l_from, l_to);
        // Must be covered by at least one configured via span
        int span_lo = -1, span_hi = -1;
        for (const auto& sp : via_spans) {
            if (sp.first <= lo && sp.second >= hi) {
                if (span_lo < 0 || (sp.second - sp.first) < (span_hi - span_lo)) {
                    span_lo = sp.first;
                    span_hi = sp.second;
                }
            }
        }
        if (span_lo < 0) return false;
        int vr = std::max(0, extra_vr);
        bool full_thru = (span_lo == 0 && span_hi == nl - 1);
        for (int dy = -vr; dy <= vr; ++dy) {
            int cy = iy + dy;
            if (cy < 0 || cy >= ny) return false;
            int row = cy * nx;
            for (int dx = -vr; dx <= vr; ++dx) {
                int cx = ix + dx;
                if (cx < 0 || cx >= nx) return false;
                int cell = row + cx;
                if (via_tht[cell]) return false;
                if (full_thru) {
                    int32_t vpn = via_pad_net[cell];
                    if (vpn != 0 && vpn != net_code) return false;
                } else {
                    for (int sl = span_lo; sl <= span_hi; ++sl) {
                        int32_t vpn = via_pad_layer[sl * size2d + cell];
                        if (vpn != 0 && vpn != net_code) return false;
                    }
                }
            }
        }
        return true;
    }

    void set_pads(const std::vector<std::tuple<double, double, double, double, int, int, bool>>& pads,
                  double pad_halo_scale = 0.45) {
        std::fill(pad_net.begin(), pad_net.end(), 0);
        std::fill(via_pad_net.begin(), via_pad_net.end(), 0);
        std::fill(via_pad_layer.begin(), via_pad_layer.end(), 0);
        std::fill(via_tht.begin(), via_tht.end(), 0);

        double pad_halo = default_clearance * pad_halo_scale;
        double via_halo = default_clearance * 0.75 + default_via_dia * 0.45;

        for (const auto& pt : pads) {
            double px, py, pw, ph;
            int nc, hl;
            bool is_thru;
            std::tie(px, py, pw, ph, nc, hl, is_thru) = pt;
            int owner = (nc > 0) ? nc : -1;

            double hw = std::max(0.04, pw * 0.45 + pad_halo);
            double hh = std::max(0.04, ph * 0.45 + pad_halo);
            int ix0 = std::max(0, (int)std::floor((px - hw - x0) / step));
            int ix1 = std::min(nx - 1, (int)std::ceil((px + hw - x0) / step));
            int iy0 = std::max(0, (int)std::floor((py - hh - y0) / step));
            int iy1 = std::min(ny - 1, (int)std::ceil((py + hh - y0) / step));

            if (is_thru || hl <= 0) {
                for (int li = 0; li < nl; ++li) {
                    int base = li * size2d;
                    for (int iy = iy0; iy <= iy1; ++iy) {
                        int row = base + iy * nx;
                        for (int ix = ix0; ix <= ix1; ++ix) {
                            mark_pad_cell(row + ix, owner);
                        }
                    }
                }
            } else if (hl >= 1 && hl <= nl) {
                int base = (hl - 1) * size2d;
                for (int iy = iy0; iy <= iy1; ++iy) {
                    int row = base + iy * nx;
                    for (int ix = ix0; ix <= ix1; ++ix) {
                        mark_pad_cell(row + ix, owner);
                    }
                }
            }

            // Via blocking box
            double vhw = pw * 0.5 + via_halo;
            double vhh = ph * 0.5 + via_halo;
            int vix0 = std::max(0, (int)std::floor((px - vhw - x0) / step));
            int vix1 = std::min(nx - 1, (int)std::ceil((px + vhw - x0) / step));
            int viy0 = std::max(0, (int)std::floor((py - vhh - y0) / step));
            int viy1 = std::min(ny - 1, (int)std::ceil((py + vhh - y0) / step));
            for (int iy = viy0; iy <= viy1; ++iy) {
                int row = iy * nx;
                for (int ix = vix0; ix <= vix1; ++ix) {
                    int cell = row + ix;
                    int32_t cur = via_pad_net[cell];
                    if (cur == 0) via_pad_net[cell] = owner;
                    else if (cur != owner) via_pad_net[cell] = -1;
                    if (is_thru || hl <= 0) {
                        for (int li = 0; li < nl; ++li) {
                            int32_t& c2 = via_pad_layer[li * size2d + cell];
                            if (c2 == 0) c2 = owner;
                            else if (c2 != owner) c2 = -1;
                        }
                    } else if (hl >= 1 && hl <= nl) {
                        int32_t& c2 = via_pad_layer[(hl - 1) * size2d + cell];
                        if (c2 == 0) c2 = owner;
                        else if (c2 != owner) c2 = -1;
                    }
                }
            }
            if (is_thru) {
                double thw = pw * 0.5 + default_via_dia * 0.35;
                double thh = ph * 0.5 + default_via_dia * 0.35;
                int tix0 = std::max(0, (int)std::floor((px - thw - x0) / step));
                int tix1 = std::min(nx - 1, (int)std::ceil((px + thw - x0) / step));
                int tiy0 = std::max(0, (int)std::floor((py - thh - y0) / step));
                int tiy1 = std::min(ny - 1, (int)std::ceil((py + thh - y0) / step));
                for (int iy = tiy0; iy <= tiy1; ++iy) {
                    int row = iy * nx;
                    for (int ix = tix0; ix <= tix1; ++ix) {
                        via_tht[row + ix] = 1;
                    }
                }
            }
        }
    }

    void clear_occupancy() {
        std::fill(occ_count.begin(), occ_count.end(), 0);
        std::fill(occ_net.begin(), occ_net.end(), 0);
    }

    void clear_history() {
        std::fill(history.begin(), history.end(), 0.0f);
    }

    void add_failure_penalty(double x, double y, int human_layer,
                             double radius_mm, float amount) {
        int ix0 = std::max(0, (int)std::floor((x - radius_mm - x0) / step));
        int ix1 = std::min(nx - 1, (int)std::ceil((x + radius_mm - x0) / step));
        int iy0 = std::max(0, (int)std::floor((y - radius_mm - y0) / step));
        int iy1 = std::min(ny - 1, (int)std::ceil((y + radius_mm - y0) / step));
        double r2 = radius_mm * radius_mm;
        int l_lo = (human_layer >= 1 && human_layer <= nl) ? (human_layer - 1) : 0;
        int l_hi = (human_layer >= 1 && human_layer <= nl) ? (human_layer - 1) : (nl - 1);
        for (int li = l_lo; li <= l_hi; ++li) {
            int base = li * size2d;
            for (int iy = iy0; iy <= iy1; ++iy) {
                double py_ = cell_y(iy);
                int row = base + iy * nx;
                for (int ix = ix0; ix <= ix1; ++ix) {
                    double px_ = cell_x(ix);
                    double d2 = (px_ - x) * (px_ - x) + (py_ - y) * (py_ - y);
                    if (d2 <= r2) {
                        history[row + ix] += amount;
                    }
                }
            }
        }
    }

    void add_committed_copper(
        const std::vector<std::tuple<double, double, double, double, double, int, int>>& tracks,
        const std::vector<std::tuple<double, double, double, int>>& vias,
        double clearance_scale = 0.75) {
        double halo = default_clearance * clearance_scale + default_width * 0.45;

        for (const auto& tr : tracks) {
            double x1, y1, x2, y2, tw;
            int hl, nc;
            std::tie(x1, y1, x2, y2, tw, hl, nc) = tr;
            if (nc <= 0 || hl < 1 || hl > nl) continue;
            double rad = tw * 0.45 + halo;
            double r2 = rad * rad;
            int ix0 = std::max(0, (int)std::floor((std::min(x1, x2) - rad - x0) / step));
            int ix1 = std::min(nx - 1, (int)std::ceil((std::max(x1, x2) + rad - x0) / step));
            int iy0 = std::max(0, (int)std::floor((std::min(y1, y2) - rad - y0) / step));
            int iy1 = std::min(ny - 1, (int)std::ceil((std::max(y1, y2) + rad - y0) / step));
            int base = (hl - 1) * size2d;
            for (int iy = iy0; iy <= iy1; ++iy) {
                double py_ = cell_y(iy);
                int row = base + iy * nx;
                for (int ix = ix0; ix <= ix1; ++ix) {
                    double px_ = cell_x(ix);
                    if (dist_pt_seg_sq(px_, py_, x1, y1, x2, y2) <= r2) {
                        int idx = row + ix;
                        if (occ_net[idx] != nc) {
                            occ_count[idx] += 1;
                            occ_net[idx] = nc;
                        }
                    }
                }
            }
        }

        for (const auto& vr : vias) {
            double vx, vy, vd;
            int nc;
            std::tie(vx, vy, vd, nc) = vr;
            if (nc <= 0) continue;
            double rad = vd * 0.45 + halo;
            int ix0 = std::max(0, (int)std::floor((vx - rad - x0) / step));
            int ix1 = std::min(nx - 1, (int)std::ceil((vx + rad - x0) / step));
            int iy0 = std::max(0, (int)std::floor((vy - rad - y0) / step));
            int iy1 = std::min(ny - 1, (int)std::ceil((vy + rad - y0) / step));
            for (int li = 0; li < nl; ++li) {
                int base = li * size2d;
                for (int iy = iy0; iy <= iy1; ++iy) {
                    int row = base + iy * nx;
                    for (int ix = ix0; ix <= ix1; ++ix) {
                        int idx = row + ix;
                        if (occ_net[idx] != nc) {
                            occ_count[idx] += 1;
                            occ_net[idx] = nc;
                        }
                    }
                }
            }
        }
    }

    void set_committed_copper(
        const std::vector<std::tuple<double, double, double, double, double, int, int>>& tracks,
        const std::vector<std::tuple<double, double, double, int>>& vias,
        double clearance_scale = 0.75) {
        clear_occupancy();
        add_committed_copper(tracks, vias, clearance_scale);
    }

    // Simplify a raw 3D cell path into turning/via waypoints
    std::vector<std::tuple<double, double, int>> simplify_cells(
        const std::vector<int>& raw_idxs,
        std::tuple<double, double, int> start_anchor,
        std::tuple<double, double, int> end_anchor,
        double min_turn_sep_mm = 2.0) const {
        std::vector<std::tuple<double, double, int>> wps;
        if (raw_idxs.empty()) return wps;
        wps.push_back(start_anchor);
        int n = (int)raw_idxs.size();
        auto decode = [&](int idx) -> std::tuple<int, int, int> {
            int li = idx / size2d;
            int rem = idx - li * size2d;
            int iy = rem / nx;
            int ix = rem - iy * nx;
            return {ix, iy, li + 1};
        };
        for (int k = 1; k < n - 1; ++k) {
            auto [px, py, pl] = decode(raw_idxs[k - 1]);
            auto [cx, cy, cl] = decode(raw_idxs[k]);
            auto [nx_, ny_, nl_] = decode(raw_idxs[k + 1]);
            if (cl != pl || nl_ != cl) {
                wps.emplace_back(cell_x(cx), cell_y(cy), cl);
                continue;
            }
            if ((cx - px) != (nx_ - cx) || (cy - py) != (ny_ - cy)) {
                double wx = cell_x(cx), wy = cell_y(cy);
                auto [lx, ly, ll] = wps.back();
                if (ll != cl || std::hypot(wx - lx, wy - ly) >= min_turn_sep_mm) {
                    wps.emplace_back(wx, wy, cl);
                }
            }
        }
        wps.push_back(end_anchor);
        return wps;
    }

    // Core multi-source / multi-target 2.5D A* (used by Stage 2 & 3)
    // Supports per-net track/via inflation (for wide power netclasses like 1.125mm!)
    // and endpoint pad-escape relaxation (for fine-pitch 0.45mm TQFP/QFN pins!).
    AStarResult route_cluster_astar(
        int net_code,
        const std::vector<std::tuple<double, double, int>>& anchors_src,
        const std::vector<std::tuple<double, double, int>>& anchors_dst,
        bool allow_soft = false,
        const std::unordered_set<int>& locked_nets = {},
        const std::unordered_map<int, int>& net_sizes = {},
        float via_cost = 14.0f,
        float soft_base_cost = 55.0f,
        float history_weight = 1.0f,
        int max_expansions = 45000,
        int extra_track_r = 0,
        int extra_via_r = 0,
        double endpoint_clear_mm = 0.55,
        bool allow_pad_escape = false) {

        AStarResult res;
        if (anchors_src.empty() || anchors_dst.empty()) return res;

        ++cur_gen;
        if (cur_gen == 0) { std::fill(seen_gen.begin(), seen_gen.end(), 0); cur_gen = 1; }
        ++cur_clear_gen;
        if (cur_clear_gen == 0) { std::fill(clear_gen.begin(), clear_gen.end(), 0); cur_clear_gen = 1; }
        ++cur_dst_gen;
        if (cur_dst_gen == 0) { std::fill(dst_gen.begin(), dst_gen.end(), 0); cur_dst_gen = 1; }

        int clear_r = std::max(1, (int)std::ceil(endpoint_clear_mm / step));
        int clear_r2 = clear_r * clear_r;
        auto mark_clear = [&](int cx, int cy) {
            for (int dy = -clear_r; dy <= clear_r; ++dy) {
                int iy = cy + dy;
                if (iy < 0 || iy >= ny) continue;
                int row = iy * nx;
                for (int dx = -clear_r; dx <= clear_r; ++dx) {
                    if (dx * dx + dy * dy > clear_r2) continue;
                    int ix = cx + dx;
                    if (ix < 0 || ix >= nx) continue;
                    clear_gen[row + ix] = cur_clear_gen;
                }
            }
        };

        std::unordered_map<int, std::tuple<double, double, int>> src_map;
        std::unordered_map<int, std::tuple<double, double, int>> dst_map;
        std::vector<std::pair<int, int>> h_targets;

        for (const auto& a : anchors_src) {
            auto [x, y, hl] = a;
            if (hl < 1 || hl > nl) continue;
            int ix = clamp_x(x), iy = clamp_y(y);
            int idx = (hl - 1) * size2d + iy * nx + ix;
            src_map[idx] = a;
            mark_clear(ix, iy);
        }
        for (const auto& a : anchors_dst) {
            auto [x, y, hl] = a;
            if (hl < 1 || hl > nl) continue;
            int ix = clamp_x(x), iy = clamp_y(y);
            int idx = (hl - 1) * size2d + iy * nx + ix;
            if (src_map.count(idx)) continue;
            dst_map[idx] = a;
            dst_gen[idx] = cur_dst_gen;
            if (h_targets.size() < 20) h_targets.emplace_back(ix, iy);
            mark_clear(ix, iy);
        }
        if (src_map.empty() || dst_map.empty()) return res;

        // Per-net inflation checks for wide tracks & wide vias (e.g. 1.125mm track, 3mm via)
        auto check_track_cell = [&](int li, int ix, int iy, bool in_end, float& extra_out, int32_t& blocker_out) -> bool {
            extra_out = 0.0f;
            blocker_out = 0;
            int base = li * size2d;
            int r = in_end ? 0 : extra_track_r;
            for (int dy = -r; dy <= r; ++dy) {
                int cy = iy + dy;
                if (cy < 0 || cy >= ny) return false;
                int row = base + cy * nx;
                for (int dx = -r; dx <= r; ++dx) {
                    int cx = ix + dx;
                    if (cx < 0 || cx >= nx) return false;
                    int nidx = row + cx;
                    if (!in_end) {
                        int32_t pn = pad_net[nidx];
                        if (pn != 0 && pn != net_code) {
                            if (!allow_pad_escape) return false;
                            extra_out += 220.0f;
                        }
                    }
                    if (!in_end && occ_count[nidx] > 0) {
                        int32_t bnet = occ_net[nidx];
                        if (bnet != net_code && bnet != 0) {
                            if (!allow_soft || locked_nets.count(bnet)) return false;
                            if (blocker_out == 0) blocker_out = bnet;
                            auto it = net_sizes.find(bnet);
                            int sz = (it != net_sizes.end()) ? std::min(it->second, 80) : 5;
                            float pen = soft_base_cost + 1.2f * (float)sz;
                            if (pen > extra_out) extra_out = pen;
                        }
                    }
                }
            }
            return true;
        };

        auto via_allowed_here = [&](int ix, int iy) -> bool {
            int vr = std::max(0, extra_via_r);
            for (int dy = -vr; dy <= vr; ++dy) {
                int cy = iy + dy;
                if (cy < 0 || cy >= ny) return false;
                int row = cy * nx;
                for (int dx = -vr; dx <= vr; ++dx) {
                    int cx = ix + dx;
                    if (cx < 0 || cx >= nx) return false;
                    int cell = row + cx;
                    if (via_tht[cell]) return false;
                    int32_t vpn = via_pad_net[cell];
                    if (vpn != 0 && vpn != net_code) return false;
                }
            }
            return true;
        };

        auto h_func = [&](int ix, int iy) -> float {
            float best = 1e9f;
            for (const auto& t : h_targets) {
                int dx = std::abs(ix - t.first);
                int dy = std::abs(iy - t.second);
                float d = (float)std::max(dx, dy) + 0.41421356f * (float)std::min(dx, dy);
                if (d < best) best = d;
            }
            return best;
        };

        using PQItem = std::pair<float, int>;
        std::priority_queue<PQItem, std::vector<PQItem>, std::greater<PQItem>> pq;

        for (const auto& kv : src_map) {
            int idx = kv.first;
            int rem = idx % size2d;
            int iy = rem / nx, ix = rem - iy * nx;
            seen_gen[idx] = cur_gen;
            g_score[idx] = 0.0f;
            parent[idx] = -1;
            pq.emplace(h_func(ix, iy), idx);
        }

        static constexpr int DX[8] = {1, -1, 0, 0, 1, 1, -1, -1};
        static constexpr int DY[8] = {0, 0, 1, -1, 1, -1, 1, -1};
        static constexpr float DC[8] = {1.0f, 1.0f, 1.0f, 1.0f, 1.41421356f, 1.41421356f, 1.41421356f, 1.41421356f};

        int goal_idx = -1;
        int expansions = 0;

        while (!pq.empty() && expansions < max_expansions) {
            auto [f_cur, idx] = pq.top();
            pq.pop();
            ++expansions;
            if (dst_gen[idx] == cur_dst_gen) {
                goal_idx = idx;
                break;
            }
            int li = idx / size2d;
            int rem = idx - li * size2d;
            int iy = rem / nx;
            int ix = rem - iy * nx;
            float g_cur = g_score[idx];
            if (f_cur > g_cur + h_func(ix, iy) + 1e-4f) continue;

            int base = li * size2d;
            for (int d = 0; d < 8; ++d) {
                int nx_i = ix + DX[d];
                int ny_i = iy + DY[d];
                if (nx_i < 0 || nx_i >= nx || ny_i < 0 || ny_i >= ny) continue;
                int cell = ny_i * nx + nx_i;
                int nidx = base + cell;
                bool in_end = (clear_gen[cell] == cur_clear_gen);

                float extra = 0.0f;
                int32_t blk = 0;
                if (!check_track_cell(li, nx_i, ny_i, in_end, extra, blk)) continue;

                float ng = g_cur + DC[d] * (1.0f + 0.25f * history_weight * history[nidx]) + history_weight * history[nidx] + extra;
                if (seen_gen[nidx] != cur_gen || ng < g_score[nidx]) {
                    seen_gen[nidx] = cur_gen;
                    g_score[nidx] = ng;
                    parent[nidx] = idx;
                    pq.emplace(ng + h_func(nx_i, ny_i), nidx);
                }
            }

            // Via transition (supports through-vias AND blind/buried HDI via spans!)
            if (!src_map.count(idx)) {
                int cell_here = iy * nx + ix;
                for (int nli = 0; nli < nl; ++nli) {
                    if (nli == li) continue;
                    if (!can_span_via(ix, iy, li, nli, net_code, extra_via_r)) continue;
                    int nidx = nli * size2d + cell_here;
                    float extra = 0.0f;
                    int32_t blk = 0;
                    if (!check_track_cell(nli, ix, iy, false, extra, blk)) continue;
                    float ng = g_cur + via_cost + history_weight * history[nidx] + extra;
                    if (seen_gen[nidx] != cur_gen || ng < g_score[nidx]) {
                        seen_gen[nidx] = cur_gen;
                        g_score[nidx] = ng;
                        parent[nidx] = idx;
                        pq.emplace(ng + h_func(ix, iy), nidx);
                    }
                }
            }
        }

        if (goal_idx < 0) return res;

        std::vector<int> raw_idxs;
        for (int c = goal_idx; c >= 0; c = parent[c]) raw_idxs.push_back(c);
        std::reverse(raw_idxs.begin(), raw_idxs.end());

        res.found = true;
        res.cell_count = (int)raw_idxs.size();
        for (int idx : raw_idxs) {
            res.path_history += history[idx];
            if (allow_soft) {
                int li = idx / size2d;
                int rem = idx - li * size2d;
                int iy = rem / nx, ix = rem - iy * nx;
                int base = li * size2d;
                int r = std::max(0, extra_track_r);
                for (int dy = -r; dy <= r; ++dy) {
                    int cy = iy + dy;
                    if (cy < 0 || cy >= ny) continue;
                    for (int dx = -r; dx <= r; ++dx) {
                        int cx = ix + dx;
                        if (cx < 0 || cx >= nx) continue;
                        int nidx = base + cy * nx + cx;
                        if (occ_count[nidx] > 0) {
                            int32_t bnet = occ_net[nidx];
                            if (bnet > 0 && bnet != net_code) {
                                res.blockers[bnet] += 1;
                                if (dx == 0 && dy == 0) {
                                    res.conflict_pts.emplace_back(cell_x(ix), cell_y(iy), li + 1);
                                }
                            }
                        }
                    }
                }
            }
        }
        res.waypoints = simplify_cells(raw_idxs, src_map[raw_idxs.front()], dst_map[raw_idxs.back()]);
        return res;
    }

    // Stage 1: Full Negotiated-Congestion PathFinder across all board edges simultaneously!
    // Each edge = (net_code, x1, y1, l1s, x2, y2, l2s).
    PathFinderResult run_pathfinder(
        const std::vector<std::tuple<int, double, double, std::vector<int>, double, double, std::vector<int>>>& edges,
        int max_iters = 18,
        float via_cost = 14.0f,
        float h_inc = 0.65f,
        int max_exp_per_edge = 12000) {

        auto t0 = std::chrono::steady_clock::now();
        PathFinderResult out;
        int E = (int)edges.size();
        out.edge_waypoints.resize(E);
        if (E == 0) return out;

        // Track per-edge routed cell list and per-net cell counts so same-net sharing is FREE!
        std::vector<std::vector<int>> edge_cells(E);
        // occ_count = total distinct-edge visits; net_cell_count = per-net sharing
        clear_occupancy();
        // Keep any pre-existing history (closed-loop failure penalties!), don't wipe it!

        // Build per-net edge indices
        std::unordered_map<int, std::vector<int>> net_to_edges;
        std::vector<int> unique_nets;
        for (int ei = 0; ei < E; ++ei) {
            int nc = std::get<0>(edges[ei]);
            if (!net_to_edges.count(nc)) unique_nets.push_back(nc);
            net_to_edges[nc].push_back(ei);
        }

        // Per-net cell ownership table (small sparse counts via unordered_map per net)
        // Better: track total distinct nets occupying each cell!
        // Maintain `cell_net_cnt[idx]` = number of distinct nets on cell `idx`,
        // and per-net `net_cells[net]` = cell -> edge_refcount.
        std::unordered_map<int, std::unordered_map<int, int>> net_cell_refs;
        std::vector<int16_t> cell_net_cnt(total_cells, 0);

        auto add_edge_cells = [&](int nc, const std::vector<int>& cells) {
            auto& refs = net_cell_refs[nc];
            for (int c : cells) {
                if (++refs[c] == 1) {
                    cell_net_cnt[c] += 1;
                }
            }
        };
        auto remove_edge_cells = [&](int nc, const std::vector<int>& cells) {
            auto& refs = net_cell_refs[nc];
            for (int c : cells) {
                auto it = refs.find(c);
                if (it != refs.end()) {
                    if (--(it->second) <= 0) {
                        refs.erase(it);
                        cell_net_cnt[c] -= 1;
                    }
                }
            }
        };

        static constexpr int DX[8] = {1, -1, 0, 0, 1, 1, -1, -1};
        static constexpr int DY[8] = {0, 0, 1, -1, 1, -1, 1, -1};
        static constexpr float DC[8] = {1.0f, 1.0f, 1.0f, 1.0f, 1.41421356f, 1.41421356f, 1.41421356f, 1.41421356f};

        auto route_one_pf = [&](int ei, float p_fac) -> std::vector<int> {
            const auto& [nc, x1, y1, l1s, x2, y2, l2s] = edges[ei];
            const auto& own_refs = net_cell_refs[nc];

            ++cur_gen;
            if (cur_gen == 0) { std::fill(seen_gen.begin(), seen_gen.end(), 0); cur_gen = 1; }
            ++cur_clear_gen;
            if (cur_clear_gen == 0) { std::fill(clear_gen.begin(), clear_gen.end(), 0); cur_clear_gen = 1; }
            ++cur_dst_gen;
            if (cur_dst_gen == 0) { std::fill(dst_gen.begin(), dst_gen.end(), 0); cur_dst_gen = 1; }

            int sx = clamp_x(x1), sy = clamp_y(y1);
            int tx = clamp_x(x2), ty = clamp_y(y2);
            int cr = std::max(1, (int)std::ceil(0.4 / step));
            for (int dy = -cr; dy <= cr; ++dy) {
                for (int dx = -cr; dx <= cr; ++dx) {
                    if (dx * dx + dy * dy > cr * cr) continue;
                    int a = sx + dx, b = sy + dy;
                    if (a >= 0 && a < nx && b >= 0 && b < ny) clear_gen[b * nx + a] = cur_clear_gen;
                    a = tx + dx; b = ty + dy;
                    if (a >= 0 && a < nx && b >= 0 && b < ny) clear_gen[b * nx + a] = cur_clear_gen;
                }
            }

            for (int dl : l2s) {
                if (dl >= 1 && dl <= nl) dst_gen[(dl - 1) * size2d + ty * nx + tx] = cur_dst_gen;
            }

            auto h_fn = [&](int ix, int iy) -> float {
                int dx = std::abs(ix - tx), dy = std::abs(iy - ty);
                return (float)std::max(dx, dy) + 0.41421356f * (float)std::min(dx, dy);
            };

            using PQItem = std::pair<float, int>;
            std::priority_queue<PQItem, std::vector<PQItem>, std::greater<PQItem>> pq;
            for (int sl : l1s) {
                if (sl < 1 || sl > nl) continue;
                int idx = (sl - 1) * size2d + sy * nx + sx;
                seen_gen[idx] = cur_gen;
                g_score[idx] = 0.0f;
                parent[idx] = -1;
                pq.emplace(h_fn(sx, sy), idx);
            }

            int goal = -1;
            int exps = 0;
            while (!pq.empty() && exps < max_exp_per_edge) {
                auto [f_cur, idx] = pq.top();
                pq.pop();
                ++exps;
                if (dst_gen[idx] == cur_dst_gen) { goal = idx; break; }
                int li = idx / size2d;
                int rem = idx - li * size2d;
                int iy = rem / nx;
                int ix = rem - iy * nx;
                float g_cur = g_score[idx];
                if (f_cur > g_cur + h_fn(ix, iy) + 1e-4f) continue;

                int base = li * size2d;
                for (int d = 0; d < 8; ++d) {
                    int nx_i = ix + DX[d], ny_i = iy + DY[d];
                    if (nx_i < 0 || nx_i >= nx || ny_i < 0 || ny_i >= ny) continue;
                    int cell = ny_i * nx + nx_i;
                    int nidx = base + cell;
                    bool in_end = (clear_gen[cell] == cur_clear_gen);
                    if (!in_end) {
                        int32_t pn = pad_net[nidx];
                        if (pn != 0 && pn != nc) continue;
                    }
                    // Present overflow from OTHER nets (own net sharing gets a small discount!)
                    bool own = own_refs.count(nidx) > 0;
                    int other_occ = cell_net_cnt[nidx] - (own ? 1 : 0);
                    float step_c = own ? (DC[d] * 0.4f) : DC[d];
                    float p_pen = (other_occ > 0) ? (1.0f + p_fac * (float)other_occ) : 1.0f;
                    float ng = g_cur + step_c * (1.0f + history[nidx]) * p_pen;
                    if (seen_gen[nidx] != cur_gen || ng < g_score[nidx]) {
                        seen_gen[nidx] = cur_gen;
                        g_score[nidx] = ng;
                        parent[nidx] = idx;
                        pq.emplace(ng + h_fn(nx_i, ny_i), nidx);
                    }
                }
                int cell_here = iy * nx + ix;
                if (!via_tht[cell_here] && !(ix == sx && iy == sy)) {
                    int32_t vpn = via_pad_net[cell_here];
                    if (vpn == 0 || vpn == nc) {
                        for (int nli = 0; nli < nl; ++nli) {
                            if (nli == li) continue;
                            int nidx = nli * size2d + cell_here;
                            int32_t pn = pad_net[nidx];
                            if (pn != 0 && pn != nc) continue;
                            bool own = own_refs.count(nidx) > 0;
                            int other_occ = cell_net_cnt[nidx] - (own ? 1 : 0);
                            float p_pen = (other_occ > 0) ? (1.0f + p_fac * (float)other_occ) : 1.0f;
                            float ng = g_cur + via_cost * (1.0f + history[nidx]) * p_pen;
                            if (seen_gen[nidx] != cur_gen || ng < g_score[nidx]) {
                                seen_gen[nidx] = cur_gen;
                                g_score[nidx] = ng;
                                parent[nidx] = idx;
                                pq.emplace(ng + h_fn(ix, iy), nidx);
                            }
                        }
                    }
                }
            }
            std::vector<int> path;
            if (goal >= 0) {
                for (int c = goal; c >= 0; c = parent[c]) path.push_back(c);
                std::reverse(path.begin(), path.end());
            }
            return path;
        };

        // Negotiated-congestion PathFinder loop
        float p_fac = 0.5f;
        int overused = 0;
        for (int it = 0; it < max_iters; ++it) {
            out.iters_run = it + 1;
            for (int ei = 0; ei < E; ++ei) {
                int nc = std::get<0>(edges[ei]);
                if (it > 0 && !edge_cells[ei].empty()) {
                    bool has_conflict = false;
                    for (int c : edge_cells[ei]) {
                        if (cell_net_cnt[c] > 1) { has_conflict = true; break; }
                    }
                    if (!has_conflict) continue;
                    remove_edge_cells(nc, edge_cells[ei]);
                }
                auto path = route_one_pf(ei, p_fac);
                edge_cells[ei] = std::move(path);
                add_edge_cells(nc, edge_cells[ei]);
            }

            // Count overused cells & update history h(c)
            overused = 0;
            for (int c = 0; c < total_cells; ++c) {
                if (cell_net_cnt[c] > 1) {
                    ++overused;
                    history[c] += h_inc * (float)(cell_net_cnt[c] - 1);
                }
            }
            if (it == 0) out.initial_overused = overused;
            out.final_overused = overused;
            if (overused == 0) break;
            p_fac = std::min(p_fac * 1.45f, 80.0f);
        }

        // Extract simplified waypoints and bottleneck-first net difficulty scores
        std::unordered_map<int, double> net_hist_max;
        std::unordered_map<int, double> net_hist_sum;
        for (int ei = 0; ei < E; ++ei) {
            const auto& [nc, x1, y1, l1s, x2, y2, l2s] = edges[ei];
            const auto& cells = edge_cells[ei];
            if (!cells.empty()) {
                int start_l = (cells.front() / size2d) + 1;
                int end_l = (cells.back() / size2d) + 1;
                out.edge_waypoints[ei] = simplify_cells(cells, {x1, y1, start_l}, {x2, y2, end_l});
                double hsum = 0.0, hmax = 0.0;
                for (int c : cells) {
                    hsum += history[c];
                    if (history[c] > hmax) hmax = history[c];
                }
                net_hist_sum[nc] += hsum;
                if (hmax > net_hist_max[nc]) net_hist_max[nc] = hmax;
            }
        }

        // Order nets: hardest / most bottleneck-contested FIRST (except giant power nets
        // with >25 edges go last or mid so they don't clog local signal escapes!)
        for (int nc : unique_nets) {
            int ne = (int)net_to_edges[nc].size();
            double score = net_hist_max[nc] * 10.0 + net_hist_sum[nc] * 0.2;
            if (ne > 25) score -= 500.0; // route giant power/GND nets via cluster bridging later
            out.net_difficulty[nc] = score;
        }
        out.net_order = unique_nets;
        std::sort(out.net_order.begin(), out.net_order.end(), [&](int a, int b) {
            return out.net_difficulty[a] > out.net_difficulty[b];
        });

        auto t1 = std::chrono::steady_clock::now();
        out.elapsed_ms = std::chrono::duration<double, std::milli>(t1 - t0).count();
        return out;
    }

    // Coupled Differential-Pair Super-Corridor 2.5D A* (v4):
    // Routes (net_p, net_n) jointly as an inflated coupled corridor, then projects out
    // synchronized left/right parallel octilinear waypoints (waypoints_p, waypoints_n).
    DiffPairResult route_diff_pair_astar(
        int net_p, int net_n,
        std::tuple<double, double, int> src_p,
        std::tuple<double, double, int> src_n,
        std::tuple<double, double, int> dst_p,
        std::tuple<double, double, int> dst_n,
        double track_w_mm = 0.15,
        double pair_gap_mm = 0.15,
        float via_cost = 16.0f,
        double endpoint_clear_mm = 1.2,
        int max_expansions = 60000) {

        DiffPairResult out;
        auto [spx, spy, spl] = src_p;
        auto [snx, sny, snl] = src_n;
        auto [dpx, dpy, dpl] = dst_p;
        auto [dnx, dny, dnl] = dst_n;

        double smx = 0.5 * (spx + snx), smy = 0.5 * (spy + sny);
        double dmx = 0.5 * (dpx + dnx), dmy = 0.5 * (dpy + dny);
        int sl_i = std::max(0, std::min(nl - 1, spl - 1));
        int dl_i = std::max(0, std::min(nl - 1, dpl - 1));

        ++cur_gen;
        if (cur_gen == 0) { std::fill(seen_gen.begin(), seen_gen.end(), 0); cur_gen = 1; }
        ++cur_clear_gen;
        if (cur_clear_gen == 0) { std::fill(clear_gen.begin(), clear_gen.end(), 0); cur_clear_gen = 1; }

        int sx = clamp_x(smx), sy = clamp_y(smy);
        int tx = clamp_x(dmx), ty = clamp_y(dmy);
        int cr = std::max(2, (int)std::ceil(endpoint_clear_mm / step));
        auto stamp_clear = [&](double wx, double wy) {
            int cx = clamp_x(wx), cy = clamp_y(wy);
            for (int dy = -cr; dy <= cr; ++dy) {
                for (int dx = -cr; dx <= cr; ++dx) {
                    if (dx * dx + dy * dy > cr * cr) continue;
                    int a = cx + dx, b = cy + dy;
                    if (a >= 0 && a < nx && b >= 0 && b < ny) clear_gen[b * nx + a] = cur_clear_gen;
                }
            }
        };
        stamp_clear(spx, spy); stamp_clear(snx, sny);
        stamp_clear(dpx, dpy); stamp_clear(dnx, dny);

        double half_pitch = 0.5 * (track_w_mm + pair_gap_mm);
        int corr_r = std::max(1, (int)std::ceil((half_pitch + 0.5 * track_w_mm) / step));
        int via_r = std::max(1, (int)std::ceil((half_pitch + 0.4 * default_via_dia) / step));

        auto cell_ok = [&](int li, int ix, int iy, bool in_end) -> bool {
            int base = li * size2d;
            int r = in_end ? 0 : corr_r;
            for (int dy = -r; dy <= r; ++dy) {
                int cy = iy + dy;
                if (cy < 0 || cy >= ny) return false;
                int row = base + cy * nx;
                for (int dx = -r; dx <= r; ++dx) {
                    int cx = ix + dx;
                    if (cx < 0 || cx >= nx) return false;
                    int nidx = row + cx;
                    if (!in_end) {
                        int32_t pn = pad_net[nidx];
                        if (pn != 0 && pn != net_p && pn != net_n) return false;
                        if (occ_count[nidx] > 0) {
                            int32_t on = occ_net[nidx];
                            if (on != net_p && on != net_n) return false;
                        }
                    }
                }
            }
            return true;
        };

        auto h_fn = [&](int ix, int iy) -> float {
            int dx = std::abs(ix - tx), dy = std::abs(iy - ty);
            return (float)std::max(dx, dy) + 0.41421356f * (float)std::min(dx, dy);
        };

        using PQItem = std::pair<float, int>;
        std::priority_queue<PQItem, std::vector<PQItem>, std::greater<PQItem>> pq;
        int start_idx = sl_i * size2d + sy * nx + sx;
        int goal_target = dl_i * size2d + ty * nx + tx;
        seen_gen[start_idx] = cur_gen;
        g_score[start_idx] = 0.0f;
        parent[start_idx] = -1;
        pq.emplace(h_fn(sx, sy), start_idx);

        static constexpr int DX[8] = {1, -1, 0, 0, 1, 1, -1, -1};
        static constexpr int DY[8] = {0, 0, 1, -1, 1, -1, 1, -1};
        static constexpr float DC[8] = {1.0f, 1.0f, 1.0f, 1.0f, 1.41421356f, 1.41421356f, 1.41421356f, 1.41421356f};

        int goal = -1;
        int exps = 0;
        while (!pq.empty() && exps < max_expansions) {
            auto [f_cur, idx] = pq.top();
            pq.pop();
            ++exps;
            if (idx == goal_target) { goal = idx; break; }
            int li = idx / size2d;
            int rem = idx - li * size2d;
            int iy = rem / nx, ix = rem - iy * nx;
            float g_cur = g_score[idx];
            if (f_cur > g_cur + h_fn(ix, iy) + 1e-4f) continue;

            for (int d = 0; d < 8; ++d) {
                int nx_i = ix + DX[d], ny_i = iy + DY[d];
                if (nx_i < 0 || nx_i >= nx || ny_i < 0 || ny_i >= ny) continue;
                int cell = ny_i * nx + nx_i;
                bool in_end = (clear_gen[cell] == cur_clear_gen);
                if (!cell_ok(li, nx_i, ny_i, in_end)) continue;
                int nidx = li * size2d + cell;
                float ng = g_cur + DC[d] * (1.0f + 0.25f * history[nidx]);
                if (seen_gen[nidx] != cur_gen || ng < g_score[nidx]) {
                    seen_gen[nidx] = cur_gen;
                    g_score[nidx] = ng;
                    parent[nidx] = idx;
                    pq.emplace(ng + h_fn(nx_i, ny_i), nidx);
                }
            }
            if (idx != start_idx) {
                int cell_here = iy * nx + ix;
                for (int nli = 0; nli < nl; ++nli) {
                    if (nli == li) continue;
                    if (!can_span_via(ix, iy, li, nli, net_p, via_r)) continue;
                    if (!cell_ok(nli, ix, iy, false)) continue;
                    int nidx = nli * size2d + cell_here;
                    float ng = g_cur + via_cost;
                    if (seen_gen[nidx] != cur_gen || ng < g_score[nidx]) {
                        seen_gen[nidx] = cur_gen;
                        g_score[nidx] = ng;
                        parent[nidx] = idx;
                        pq.emplace(ng + h_fn(ix, iy), nidx);
                    }
                }
            }
        }
        if (goal < 0) return out;

        std::vector<int> raw_idxs;
        for (int c = goal; c >= 0; c = parent[c]) raw_idxs.push_back(c);
        std::reverse(raw_idxs.begin(), raw_idxs.end());
        out.found = true;
        out.centerline = simplify_cells(raw_idxs, {smx, smy, spl}, {dmx, dmy, dpl});

        // Compute left/right offset polarity so P stays on its own side without crossing N!
        double sign_p = 1.0;
        if (out.centerline.size() >= 2) {
            double tx0 = std::get<0>(out.centerline[1]) - std::get<0>(out.centerline[0]);
            double ty0 = std::get<1>(out.centerline[1]) - std::get<1>(out.centerline[0]);
            double tlen = std::hypot(tx0, ty0) + 1e-9;
            double nx0 = -ty0 / tlen, ny0 = tx0 / tlen;
            double dot_p = (spx - smx) * nx0 + (spy - smy) * ny0;
            if (dot_p < 0.0) sign_p = -1.0;
        }

        // Project centerline to coupled parallel waypoints_p & waypoints_n
        out.waypoints_p.push_back(src_p);
        out.waypoints_n.push_back(src_n);
        int M = (int)out.centerline.size();
        for (int i = 1; i + 1 < M; ++i) {
            auto [x0c, y0c, l0c] = out.centerline[i - 1];
            auto [x1c, y1c, l1c] = out.centerline[i];
            auto [x2c, y2c, l2c] = out.centerline[i + 1];
            double dx1 = x1c - x0c, dy1 = y1c - y0c;
            double len1 = std::hypot(dx1, dy1);
            double dx2 = x2c - x1c, dy2 = y2c - y1c;
            double len2 = std::hypot(dx2, dy2);
            double nx_v = 0.0, ny_v = 1.0;
            if (len1 > 1e-4 && len2 > 1e-4) {
                double n1x = -dy1 / len1, n1y = dx1 / len1;
                double n2x = -dy2 / len2, n2y = dx2 / len2;
                double bx = n1x + n2x, by = n1y + n2y;
                double bl = std::hypot(bx, by);
                if (bl > 1e-3) { nx_v = bx / bl; ny_v = by / bl; }
                else { nx_v = n1x; ny_v = n1y; }
            } else if (len1 > 1e-4) {
                nx_v = -dy1 / len1; ny_v = dx1 / len1;
            } else if (len2 > 1e-4) {
                nx_v = -dy2 / len2; ny_v = dx2 / len2;
            }
            // Extra lateral offset when placing a paired via so the two vias don't short!
            bool is_via_node = (l1c != l0c || l1c != l2c);
            double off = is_via_node ? std::max(half_pitch, 0.55 * (default_via_dia + default_clearance)) : half_pitch;
            out.waypoints_p.emplace_back(x1c + sign_p * off * nx_v, y1c + sign_p * off * ny_v, l1c);
            out.waypoints_n.emplace_back(x1c - sign_p * off * nx_v, y1c - sign_p * off * ny_v, l1c);
        }
        out.waypoints_p.push_back(dst_p);
        out.waypoints_n.push_back(dst_n);

        double tot = 0.0;
        for (int i = 1; i < M; ++i) {
            tot += std::hypot(
                std::get<0>(out.centerline[i]) - std::get<0>(out.centerline[i - 1]),
                std::get<1>(out.centerline[i]) - std::get<1>(out.centerline[i - 1])
            );
        }
        out.est_length_mm = tot;
        return out;
    }
};

PYBIND11_MODULE(pf_core, m) {
    m.doc() = "Fast C++17 2.5D Negotiated-Congestion PathFinder & Cluster A*";

    py::class_<AStarResult>(m, "AStarResult")
        .def_readonly("found", &AStarResult::found)
        .def_readonly("waypoints", &AStarResult::waypoints)
        .def_readonly("blockers", &AStarResult::blockers)
        .def_readonly("conflict_pts", &AStarResult::conflict_pts)
        .def_readonly("path_history", &AStarResult::path_history)
        .def_readonly("cell_count", &AStarResult::cell_count);

    py::class_<DiffPairResult>(m, "DiffPairResult")
        .def_readonly("found", &DiffPairResult::found)
        .def_readonly("centerline", &DiffPairResult::centerline)
        .def_readonly("waypoints_p", &DiffPairResult::waypoints_p)
        .def_readonly("waypoints_n", &DiffPairResult::waypoints_n)
        .def_readonly("est_length_mm", &DiffPairResult::est_length_mm);

    py::class_<PathFinderResult>(m, "PathFinderResult")
        .def_readonly("net_order", &PathFinderResult::net_order)
        .def_readonly("net_difficulty", &PathFinderResult::net_difficulty)
        .def_readonly("edge_waypoints", &PathFinderResult::edge_waypoints)
        .def_readonly("iters_run", &PathFinderResult::iters_run)
        .def_readonly("initial_overused", &PathFinderResult::initial_overused)
        .def_readonly("final_overused", &PathFinderResult::final_overused)
        .def_readonly("elapsed_ms", &PathFinderResult::elapsed_ms);

    py::class_<GridRouter>(m, "GridRouter")
        .def(py::init<double, double, double, double, int, double, double, double, double>(),
             py::arg("x0"), py::arg("y0"), py::arg("width"), py::arg("height"),
             py::arg("n_layers"), py::arg("step_mm"),
             py::arg("default_clearance"), py::arg("default_width"), py::arg("default_via_dia"))
        .def_readonly("nx", &GridRouter::nx)
        .def_readonly("ny", &GridRouter::ny)
        .def_readonly("nl", &GridRouter::nl)
        .def_readonly("step", &GridRouter::step)
        .def("set_pads", &GridRouter::set_pads,
             py::arg("pads"), py::arg("pad_halo_scale") = 0.45)
        .def("set_via_spans", &GridRouter::set_via_spans,
             py::arg("spans_1based"))
        .def("route_diff_pair_astar", &GridRouter::route_diff_pair_astar,
             py::arg("net_p"), py::arg("net_n"),
             py::arg("src_p"), py::arg("src_n"),
             py::arg("dst_p"), py::arg("dst_n"),
             py::arg("track_w_mm") = 0.15,
             py::arg("pair_gap_mm") = 0.15,
             py::arg("via_cost") = 16.0f,
             py::arg("endpoint_clear_mm") = 1.2,
             py::arg("max_expansions") = 60000)
        .def("clear_occupancy", &GridRouter::clear_occupancy)
        .def("clear_history", &GridRouter::clear_history)
        .def("add_failure_penalty", &GridRouter::add_failure_penalty,
             py::arg("x"), py::arg("y"), py::arg("human_layer"),
             py::arg("radius_mm") = 1.5, py::arg("amount") = 5.0f)
        .def("add_committed_copper", &GridRouter::add_committed_copper,
             py::arg("tracks"), py::arg("vias"), py::arg("clearance_scale") = 0.75)
        .def("set_committed_copper", &GridRouter::set_committed_copper,
             py::arg("tracks"), py::arg("vias"), py::arg("clearance_scale") = 0.75)
        .def("route_cluster_astar", &GridRouter::route_cluster_astar,
             py::arg("net_code"), py::arg("anchors_src"), py::arg("anchors_dst"),
             py::arg("allow_soft") = false,
             py::arg("locked_nets") = std::unordered_set<int>{},
             py::arg("net_sizes") = std::unordered_map<int, int>{},
             py::arg("via_cost") = 14.0f,
             py::arg("soft_base_cost") = 55.0f,
             py::arg("history_weight") = 1.0f,
             py::arg("max_expansions") = 45000,
             py::arg("extra_track_r") = 0,
             py::arg("extra_via_r") = 0,
             py::arg("endpoint_clear_mm") = 0.55,
             py::arg("allow_pad_escape") = false)
        .def("run_pathfinder", &GridRouter::run_pathfinder,
             py::arg("edges"), py::arg("max_iters") = 18,
             py::arg("via_cost") = 14.0f, py::arg("h_inc") = 0.65f,
             py::arg("max_exp_per_edge") = 12000);
}
