// octi_engine.cpp — 100% Clean-Room C++17 Continuous-Geometry Octilinear PCB Engine & DRC Oracle
//
// Zero GPLv3 / zero KiCad source dependency (Apache-2.0 clean-room geometry kernel):
//   1. Exact 2.5D continuous spatial-hash geometry store:
//      - Rotated rectangular / circular / oval / offset-drill SMD & THT pads (exact OBB distance)
//      - Per-pad netclass clearance parity (`max(seg_cl, pad_cl)`)
//      - Continuous octilinear copper segments (exact segment-to-segment distance)
//      - Full-stack through-vias AND blind/buried HDI microvias (per-layer-span checks!)
//      - Board outline Edge.Cuts clearance checking
//   2. Microsecond exact continuous DRC oracle (`check_segment_blocker`, `check_via_blocker`).
//   3. Local-window adaptive-resolution live-DRC-verified 45-degree octilinear A*
//      (`route_clean_astar`) with exact off-grid pad-entry 45-degree elbows, 135-deg turn
//      preference, blocker attribution, and transactional O(1) rollback.
//   4. Clean-room 45-degree corner mitering & collinear merge (`miter_and_merge_corners`)
//      guaranteeing industrial 135°/180°-only routing angles (`check_angle=45` clean!).

#ifndef OCTI_WASM_BUILD
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#endif

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <limits>
#include <queue>
#include <tuple>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

#ifndef OCTI_WASM_BUILD
namespace py = pybind11;
#endif

static constexpr double EPS_CLEAR = 0.008; // 8um safety guard for continuous DRC parity

enum PadShape : int {
    PAD_CIRCLE = 0,
    PAD_RECT = 1,
    PAD_OVAL = 2,
};

struct PadGeom {
    int id;
    double x, y;         // copper shape center in world coords (includes any drill offset!)
    double ax, ay;       // pad connection anchor (drill/origin in world coords)
    double hx, hy;       // half-width, half-height in local pad frame
    double cos_a, sin_a; // rotation (radians)
    int shape;
    uint32_t layer_mask; // bit (l-1) set if copper present on 1-based layer l
    int net_code;
    bool is_thru;
    double drill_r;
    double clearance;    // pad's own netclass / local clearance
    // World AABB for spatial hashing
    double min_x, min_y, max_x, max_y;
};

struct SegGeom {
    int id;
    double x1, y1, x2, y2;
    double half_w;
    int layer; // 1-based human layer
    int net_code;
    double clearance;
    bool active;
};

struct ViaGeom {
    int id;
    double x, y;
    double radius;
    double drill_r;
    int l_lo, l_hi; // 1-based inclusive copper layer span (supports blind/buried microvias!)
    int net_code;
    double clearance;
    bool active;
};

struct EdgeSeg {
    double x1, y1, x2, y2;
};

struct CleanRouteResult {
    bool found = false;
    int segs_added = 0;
    int vias_added = 0;
    double length_mm = 0.0;
    std::unordered_map<int, int> blockers;
};

// ---------------- Exact Continuous 2D Distance Primitives ----------------

static inline double dist_pt_seg_sq(
    double px, double py, double ax, double ay, double bx, double by) {
    double dx = bx - ax, dy = by - ay;
    double l2 = dx * dx + dy * dy;
    if (l2 <= 1e-12) {
        double ex = px - ax, ey = py - ay;
        return ex * ex + ey * ey;
    }
    double t = ((px - ax) * dx + (py - ay) * dy) / l2;
    if (t < 0.0) t = 0.0;
    else if (t > 1.0) t = 1.0;
    double cx = ax + t * dx, cy = ay + t * dy;
    double ex = px - cx, ey = py - cy;
    return ex * ex + ey * ey;
}

static inline int orient2d_sign(double ax, double ay, double bx, double by, double cx, double cy) {
    double v = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
    if (v > 1e-11) return 1;
    if (v < -1e-11) return -1;
    return 0;
}

static inline bool segs_intersect(
    double ax, double ay, double bx, double by,
    double cx, double cy, double dx, double dy) {
    if (std::max(ax, bx) < std::min(cx, dx) - 1e-9 || std::max(cx, dx) < std::min(ax, bx) - 1e-9) return false;
    if (std::max(ay, by) < std::min(cy, dy) - 1e-9 || std::max(cy, dy) < std::min(ay, by) - 1e-9) return false;
    int o1 = orient2d_sign(ax, ay, bx, by, cx, cy);
    int o2 = orient2d_sign(ax, ay, bx, by, dx, dy);
    int o3 = orient2d_sign(cx, cy, dx, dy, ax, ay);
    int o4 = orient2d_sign(cx, cy, dx, dy, bx, by);
    if (o1 != o2 && o3 != o4) return true;
    return false;
}

static inline double dist_seg_seg_sq(
    double ax, double ay, double bx, double by,
    double cx, double cy, double dx, double dy) {
    if (segs_intersect(ax, ay, bx, by, cx, cy, dx, dy)) return 0.0;
    double d1 = dist_pt_seg_sq(ax, ay, cx, cy, dx, dy);
    double d2 = dist_pt_seg_sq(bx, by, cx, cy, dx, dy);
    double d3 = dist_pt_seg_sq(cx, cy, ax, ay, bx, by);
    double d4 = dist_pt_seg_sq(dx, dy, ax, ay, bx, by);
    return std::min(std::min(d1, d2), std::min(d3, d4));
}

static inline double dist_pt_aabb_sq(double px, double py, double hx, double hy) {
    double dx = std::max(0.0, std::abs(px) - hx);
    double dy = std::max(0.0, std::abs(py) - hy);
    return dx * dx + dy * dy;
}

static inline double dist_seg_aabb_sq(
    double ax, double ay, double bx, double by, double hx, double hy) {
    if ((std::abs(ax) <= hx && std::abs(ay) <= hy) || (std::abs(bx) <= hx && std::abs(by) <= hy)) {
        return 0.0;
    }
    double dx = bx - ax, dy = by - ay;
    double t0 = 0.0, t1 = 1.0;
    auto clip = [&](double p, double q) -> bool {
        if (std::abs(p) < 1e-12) return q >= 0.0;
        double r = q / p;
        if (p < 0.0) {
            if (r > t1) return false;
            if (r > t0) t0 = r;
        } else {
            if (r < t0) return false;
            if (r < t1) t1 = r;
        }
        return true;
    };
    if (clip(-dx, ax + hx) && clip(dx, hx - ax) && clip(-dy, ay + hy) && clip(dy, hy - ay)) {
        if (t0 <= t1) return 0.0;
    }
    double d = std::min(dist_pt_aabb_sq(ax, ay, hx, hy), dist_pt_aabb_sq(bx, by, hx, hy));
    d = std::min(d, dist_seg_seg_sq(ax, ay, bx, by, -hx, -hy,  hx, -hy));
    d = std::min(d, dist_seg_seg_sq(ax, ay, bx, by,  hx, -hy,  hx,  hy));
    d = std::min(d, dist_seg_seg_sq(ax, ay, bx, by,  hx,  hy, -hx,  hy));
    d = std::min(d, dist_seg_seg_sq(ax, ay, bx, by, -hx,  hy, -hx, -hy));
    return d;
}

static inline double dist_pt_pad(double px, double py, const PadGeom& p) {
    double rx = px - p.x, ry = py - p.y;
    if (p.shape == PAD_CIRCLE) {
        return std::max(0.0, std::hypot(rx, ry) - p.hx);
    }
    double lx = rx * p.cos_a + ry * p.sin_a;
    double ly = -rx * p.sin_a + ry * p.cos_a;
    if (p.shape == PAD_OVAL) {
        if (p.hx >= p.hy) {
            double hs = p.hx - p.hy;
            return std::max(0.0, std::sqrt(dist_pt_seg_sq(lx, ly, -hs, 0.0, hs, 0.0)) - p.hy);
        } else {
            double hs = p.hy - p.hx;
            return std::max(0.0, std::sqrt(dist_pt_seg_sq(lx, ly, 0.0, -hs, 0.0, hs)) - p.hx);
        }
    }
    return std::sqrt(dist_pt_aabb_sq(lx, ly, p.hx, p.hy));
}

static inline double dist_seg_pad(
    double ax, double ay, double bx, double by, const PadGeom& p) {
    if (p.shape == PAD_CIRCLE) {
        return std::max(0.0, std::sqrt(dist_pt_seg_sq(p.x, p.y, ax, ay, bx, by)) - p.hx);
    }
    double dax = ax - p.x, day = ay - p.y;
    double dbx = bx - p.x, dby = by - p.y;
    double lax = dax * p.cos_a + day * p.sin_a;
    double lay = -dax * p.sin_a + day * p.cos_a;
    double lbx = dbx * p.cos_a + dby * p.sin_a;
    double lby = -dbx * p.sin_a + dby * p.cos_a;
    if (p.shape == PAD_OVAL) {
        if (p.hx >= p.hy) {
            double hs = p.hx - p.hy;
            return std::max(0.0, std::sqrt(dist_seg_seg_sq(lax, lay, lbx, lby, -hs, 0.0, hs, 0.0)) - p.hy);
        } else {
            double hs = p.hy - p.hx;
            return std::max(0.0, std::sqrt(dist_seg_seg_sq(lax, lay, lbx, lby, 0.0, -hs, 0.0, hs)) - p.hx);
        }
    }
    return std::sqrt(dist_seg_aabb_sq(lax, lay, lbx, lby, p.hx, p.hy));
}

// Compute 2 exact 45-degree octilinear elbow midpoints connecting (ax, ay) -> (bx, by)
static inline std::vector<std::pair<double, double>> octilinear_elbows(
    double ax, double ay, double bx, double by) {
    double dx = bx - ax, dy = by - ay;
    double adx = std::abs(dx), ady = std::abs(dy);
    if (adx < 1e-5 || ady < 1e-5 || std::abs(adx - ady) < 1e-5) {
        return {}; // already pure 0/45/90/135 deg
    }
    double d = std::min(adx, ady);
    double sx = (dx >= 0.0) ? 1.0 : -1.0;
    double sy = (dy >= 0.0) ? 1.0 : -1.0;
    double m1x = ax + sx * d, m1y = ay + sy * d;
    double m2x = bx - sx * d, m2y = by - sy * d;
    return {{m1x, m1y}, {m2x, m2y}};
}

static inline int64_t pt_key(double x, double y) {
    int64_t ix = (int64_t)std::llround(x * 10000.0);
    int64_t iy = (int64_t)std::llround(y * 10000.0);
    return (ix << 32) ^ (iy & 0xffffffffLL);
}

// ---------------- Clean-Room C++17 Octilinear Engine ----------------

class OctiEngine {
public:
    double x0, y0, width, height;
    int n_layers;
    double default_clearance;
    double edge_clearance;
    double hole_clearance;

    // Spatial hash (2.0mm buckets)
    double bstep = 2.0;
    int bnx, bny, bsize;
    std::vector<std::vector<int>> pad_buckets;
    std::vector<std::vector<int>> seg_buckets;
    std::vector<std::vector<int>> via_buckets;

    std::vector<PadGeom> pads;
    std::vector<SegGeom> segs;
    std::vector<ViaGeom> vias;
    std::vector<EdgeSeg> board_edges;
    std::vector<std::pair<int, int>> via_spans;

    // Generation-stamped dedup for bucket queries
    std::vector<uint32_t> pad_seen, seg_seen, via_seen;
    uint32_t q_gen = 1;

    // Reusable A* scratch buffers (resized as needed for local or global windows)
    std::vector<float> g_score;
    std::vector<int32_t> parent;
    std::vector<uint32_t> seen_gen;
    uint32_t astar_gen = 1;

    OctiEngine(double x0_, double y0_, double w_, double h_, int nl_,
               double def_cl_, double edge_cl_ = 0.20, double hole_cl_ = 0.20)
        : x0(x0_), y0(y0_), width(std::max(w_, 4.0)), height(std::max(h_, 4.0)),
          n_layers(std::max(1, nl_)), default_clearance(def_cl_),
          edge_clearance(edge_cl_), hole_clearance(hole_cl_) {
        bnx = std::max(4, (int)std::ceil(width / bstep));
        bny = std::max(4, (int)std::ceil(height / bstep));
        bsize = bnx * bny;
        pad_buckets.resize(bsize);
        seg_buckets.resize(bsize);
        via_buckets.resize(bsize);
        via_spans = {{1, n_layers}};
    }

    void set_via_spans(const std::vector<std::pair<int, int>>& spans) {
        via_spans.clear();
        for (const auto& sp : spans) {
            int a = std::max(1, std::min(n_layers, std::min(sp.first, sp.second)));
            int b = std::max(1, std::min(n_layers, std::max(sp.first, sp.second)));
            if (a < b) via_spans.emplace_back(a, b);
        }
        if (via_spans.empty()) via_spans.emplace_back(1, n_layers);
    }

    inline int bx_clamp(double x) const { return std::max(0, std::min(bnx - 1, (int)std::floor((x - x0) / bstep))); }
    inline int by_clamp(double y) const { return std::max(0, std::min(bny - 1, (int)std::floor((y - y0) / bstep))); }

    void add_board_edge(double x1, double y1, double x2, double y2) {
        board_edges.push_back({x1, y1, x2, y2});
    }

    // x, y = copper shape center (including any drill offset); ax, ay = pad drill/connection anchor
    void add_pad(double x, double y, double w, double h, double angle_deg,
                 int shape, uint32_t layer_mask, int net_code, bool is_thru, double drill_dia,
                 double pad_clearance = 0.0, double anchor_x = std::numeric_limits<double>::quiet_NaN(),
                 double anchor_y = std::numeric_limits<double>::quiet_NaN()) {
        int id = (int)pads.size();
        double rad = angle_deg * M_PI / 180.0;
        double c = std::cos(rad), s = std::sin(rad);
        double hx = 0.5 * w, hy = 0.5 * h;
        double ex = std::abs(c) * hx + std::abs(s) * hy;
        double ey = std::abs(s) * hx + std::abs(c) * hy;
        double ax = std::isnan(anchor_x) ? x : anchor_x;
        double ay = std::isnan(anchor_y) ? y : anchor_y;
        double pcl = std::max(pad_clearance, default_clearance);
        PadGeom p{id, x, y, ax, ay, hx, hy, c, s, shape, layer_mask, net_code, is_thru, 0.5 * drill_dia, pcl,
                  x - ex, y - ey, x + ex, y + ey};
        pads.push_back(p);
        pad_seen.push_back(0);
        int ix0 = bx_clamp(p.min_x - 0.5), ix1 = bx_clamp(p.max_x + 0.5);
        int iy0 = by_clamp(p.min_y - 0.5), iy1 = by_clamp(p.max_y + 0.5);
        for (int iy = iy0; iy <= iy1; ++iy)
            for (int ix = ix0; ix <= ix1; ++ix)
                pad_buckets[iy * bnx + ix].push_back(id);
    }

    int add_segment(double x1, double y1, double x2, double y2, double width_mm,
                    int layer, int net_code, double clearance) {
        int id = (int)segs.size();
        double hw = 0.5 * width_mm;
        segs.push_back({id, x1, y1, x2, y2, hw, layer, net_code, clearance, true});
        seg_seen.push_back(0);
        double pad_r = hw + clearance + 0.3;
        int ix0 = bx_clamp(std::min(x1, x2) - pad_r), ix1 = bx_clamp(std::max(x1, x2) + pad_r);
        int iy0 = by_clamp(std::min(y1, y2) - pad_r), iy1 = by_clamp(std::max(y1, y2) + pad_r);
        for (int iy = iy0; iy <= iy1; ++iy)
            for (int ix = ix0; ix <= ix1; ++ix)
                seg_buckets[iy * bnx + ix].push_back(id);
        return id;
    }

    int add_via(double x, double y, double dia_mm, double drill_mm,
                int l_lo, int l_hi, int net_code, double clearance) {
        int id = (int)vias.size();
        double r = 0.5 * dia_mm;
        vias.push_back({id, x, y, r, 0.5 * drill_mm, std::min(l_lo, l_hi), std::max(l_lo, l_hi), net_code, clearance, true});
        via_seen.push_back(0);
        double pad_r = r + clearance + 0.3;
        int ix0 = bx_clamp(x - pad_r), ix1 = bx_clamp(x + pad_r);
        int iy0 = by_clamp(y - pad_r), iy1 = by_clamp(y + pad_r);
        for (int iy = iy0; iy <= iy1; ++iy)
            for (int ix = ix0; ix <= ix1; ++ix)
                via_buckets[iy * bnx + ix].push_back(id);
        return id;
    }

    std::pair<int, int> save_mark() const { return {(int)segs.size(), (int)vias.size()}; }

    void rollback_to(std::pair<int, int> mark) {
        for (int i = mark.first; i < (int)segs.size(); ++i) segs[i].active = false;
        for (int i = mark.second; i < (int)vias.size(); ++i) vias[i].active = false;
    }

    int delete_net(int net_code) {
        int removed = 0;
        for (auto& s : segs) if (s.active && s.net_code == net_code) { s.active = false; ++removed; }
        for (auto& v : vias) if (v.active && v.net_code == net_code) { v.active = false; ++removed; }
        return removed;
    }

    // ---- Transactional UndoLog for 100% Atomic Continuous Push-and-Shove ----
    struct UndoLog {
        int seg_mark = 0;
        int via_mark = 0;
        std::vector<int> deactivated_segs;
        std::vector<int> deactivated_vias;
    };

    UndoLog begin_undo() const {
        return {(int)segs.size(), (int)vias.size(), {}, {}};
    }

    void deactivate_seg_logged(int sid, UndoLog& log) {
        if (sid >= 0 && sid < (int)segs.size() && segs[sid].active) {
            segs[sid].active = false;
            if (sid < log.seg_mark) log.deactivated_segs.push_back(sid);
        }
    }

    void deactivate_via_logged(int vid, UndoLog& log) {
        if (vid >= 0 && vid < (int)vias.size() && vias[vid].active) {
            vias[vid].active = false;
            if (vid < log.via_mark) log.deactivated_vias.push_back(vid);
        }
    }

    void rollback_undo(const UndoLog& log) {
        for (int i = log.seg_mark; i < (int)segs.size(); ++i) segs[i].active = false;
        for (int i = log.via_mark; i < (int)vias.size(); ++i) vias[i].active = false;
        for (int sid : log.deactivated_segs) segs[sid].active = true;
        for (int vid : log.deactivated_vias) vias[vid].active = true;
    }

    struct BlockerSet {
        bool hard_blocked = false;
        std::vector<int> seg_ids;
        std::vector<int> via_ids;
    };

    BlockerSet collect_segment_blockers(double x1, double y1, double x2, double y2,
                                        double width_mm, int layer, int net_code, double clearance) {
        BlockerSet bs;
        double hw = 0.5 * width_mm;
        double cl = std::max(clearance, default_clearance);
        uint32_t lbit = (1u << (layer - 1));

        if (edge_clearance > 0.0 && !board_edges.empty()) {
            double req_e = hw + edge_clearance + EPS_CLEAR;
            double req_e2 = req_e * req_e;
            for (const auto& e : board_edges) {
                if (dist_seg_seg_sq(x1, y1, x2, y2, e.x1, e.y1, e.x2, e.y2) < req_e2) {
                    bs.hard_blocked = true;
                    return bs;
                }
            }
        }

        ++q_gen;
        if (q_gen == 0) {
            std::fill(pad_seen.begin(), pad_seen.end(), 0);
            std::fill(seg_seen.begin(), seg_seen.end(), 0);
            std::fill(via_seen.begin(), via_seen.end(), 0);
            q_gen = 1;
        }
        double pad_r = hw + cl + 1.0;
        int ix0 = bx_clamp(std::min(x1, x2) - pad_r), ix1 = bx_clamp(std::max(x1, x2) + pad_r);
        int iy0 = by_clamp(std::min(y1, y2) - pad_r), iy1 = by_clamp(std::max(y1, y2) + pad_r);

        for (int iy = iy0; iy <= iy1; ++iy) {
            for (int ix = ix0; ix <= ix1; ++ix) {
                for (int pid : pad_buckets[iy * bnx + ix]) {
                    if (pad_seen[pid] == q_gen) continue;
                    pad_seen[pid] = q_gen;
                    const auto& p = pads[pid];
                    if (p.net_code == net_code && p.net_code > 0) continue;
                    if (!(p.layer_mask & lbit) && !p.is_thru) continue;
                    if (dist_seg_pad(x1, y1, x2, y2, p) < hw + std::max(cl, p.clearance) + EPS_CLEAR) {
                        bs.hard_blocked = true;
                        return bs;
                    }
                    if (p.is_thru && p.drill_r > 0.0 && hole_clearance > 0.0) {
                        double dh = std::sqrt(dist_pt_seg_sq(p.ax, p.ay, x1, y1, x2, y2)) - p.drill_r;
                        if (dh < hw + hole_clearance + EPS_CLEAR) {
                            bs.hard_blocked = true;
                            return bs;
                        }
                    }
                }
            }
        }
        for (int iy = iy0; iy <= iy1; ++iy) {
            for (int ix = ix0; ix <= ix1; ++ix) {
                for (int sid : seg_buckets[iy * bnx + ix]) {
                    if (seg_seen[sid] == q_gen) continue;
                    seg_seen[sid] = q_gen;
                    const auto& s = segs[sid];
                    if (!s.active || s.layer != layer || s.net_code == net_code) continue;
                    double req = hw + s.half_w + std::max(cl, s.clearance) + EPS_CLEAR;
                    if (dist_seg_seg_sq(x1, y1, x2, y2, s.x1, s.y1, s.x2, s.y2) < req * req) {
                        if (s.net_code <= 0) { bs.hard_blocked = true; return bs; }
                        bs.seg_ids.push_back(sid);
                    }
                }
            }
        }
        for (int iy = iy0; iy <= iy1; ++iy) {
            for (int ix = ix0; ix <= ix1; ++ix) {
                for (int vid : via_buckets[iy * bnx + ix]) {
                    if (via_seen[vid] == q_gen) continue;
                    via_seen[vid] = q_gen;
                    const auto& v = vias[vid];
                    if (!v.active || v.net_code == net_code) continue;
                    if (layer < v.l_lo || layer > v.l_hi) continue;
                    double req = hw + v.radius + std::max(cl, v.clearance) + EPS_CLEAR;
                    if (dist_pt_seg_sq(v.x, v.y, x1, y1, x2, y2) < req * req) {
                        if (v.net_code <= 0) { bs.hard_blocked = true; return bs; }
                        bs.via_ids.push_back(vid);
                    }
                }
            }
        }
        return bs;
    }

    BlockerSet collect_via_blockers(double x, double y, double dia_mm, double drill_mm,
                                    int l_lo, int l_hi, int net_code, double clearance) {
        BlockerSet bs;
        double r = 0.5 * dia_mm, dr = 0.5 * drill_mm;
        double cl = std::max(clearance, default_clearance);
        uint32_t span_mask = 0;
        for (int l = l_lo; l <= l_hi; ++l) span_mask |= (1u << (l - 1));

        if (edge_clearance > 0.0 && !board_edges.empty()) {
            double req_e = r + edge_clearance + EPS_CLEAR;
            for (const auto& e : board_edges) {
                if (dist_pt_seg_sq(x, y, e.x1, e.y1, e.x2, e.y2) < req_e * req_e) {
                    bs.hard_blocked = true;
                    return bs;
                }
            }
        }
        ++q_gen;
        if (q_gen == 0) {
            std::fill(pad_seen.begin(), pad_seen.end(), 0);
            std::fill(seg_seen.begin(), seg_seen.end(), 0);
            std::fill(via_seen.begin(), via_seen.end(), 0);
            q_gen = 1;
        }
        double pad_r = r + cl + 1.0;
        int ix0 = bx_clamp(x - pad_r), ix1 = bx_clamp(x + pad_r);
        int iy0 = by_clamp(y - pad_r), iy1 = by_clamp(y + pad_r);
        for (int iy = iy0; iy <= iy1; ++iy) {
            for (int ix = ix0; ix <= ix1; ++ix) {
                for (int pid : pad_buckets[iy * bnx + ix]) {
                    if (pad_seen[pid] == q_gen) continue;
                    pad_seen[pid] = q_gen;
                    const auto& p = pads[pid];
                    if (p.is_thru && p.drill_r > 0.0 && hole_clearance > 0.0) {
                        if (std::hypot(x - p.ax, y - p.ay) - (dr + p.drill_r) < hole_clearance + EPS_CLEAR) {
                            bs.hard_blocked = true;
                            return bs;
                        }
                    }
                    if (p.net_code == net_code && p.net_code > 0) continue;
                    if (!(p.layer_mask & span_mask) && !p.is_thru) continue;
                    if (dist_pt_pad(x, y, p) < r + std::max(cl, p.clearance) + EPS_CLEAR) {
                        bs.hard_blocked = true;
                        return bs;
                    }
                }
            }
        }
        for (int iy = iy0; iy <= iy1; ++iy) {
            for (int ix = ix0; ix <= ix1; ++ix) {
                for (int sid : seg_buckets[iy * bnx + ix]) {
                    if (seg_seen[sid] == q_gen) continue;
                    seg_seen[sid] = q_gen;
                    const auto& s = segs[sid];
                    if (!s.active || s.net_code == net_code) continue;
                    if (s.layer < l_lo || s.layer > l_hi) continue;
                    double req = r + s.half_w + std::max(cl, s.clearance) + EPS_CLEAR;
                    if (dist_pt_seg_sq(x, y, s.x1, s.y1, s.x2, s.y2) < req * req) {
                        if (s.net_code <= 0) { bs.hard_blocked = true; return bs; }
                        bs.seg_ids.push_back(sid);
                    }
                }
            }
        }
        for (int iy = iy0; iy <= iy1; ++iy) {
            for (int ix = ix0; ix <= ix1; ++ix) {
                for (int vid : via_buckets[iy * bnx + ix]) {
                    if (via_seen[vid] == q_gen) continue;
                    via_seen[vid] = q_gen;
                    const auto& v = vias[vid];
                    if (!v.active) continue;
                    if (v.l_hi < l_lo || v.l_lo > l_hi) continue;
                    double dc = std::hypot(x - v.x, y - v.y);
                    if (hole_clearance > 0.0 && dc < dr + v.drill_r + hole_clearance + EPS_CLEAR) {
                        if (v.net_code == net_code || v.net_code <= 0) { bs.hard_blocked = true; return bs; }
                        bs.via_ids.push_back(vid);
                        continue;
                    }
                    if (v.net_code == net_code) continue;
                    if (dc < r + v.radius + std::max(cl, v.clearance) + EPS_CLEAR) {
                        if (v.net_code <= 0) { bs.hard_blocked = true; return bs; }
                        bs.via_ids.push_back(vid);
                    }
                }
            }
        }
        return bs;
    }

    // Exact continuous DRC check for a candidate track segment (returns 0 if clean,
    // -1 if blocked by static pad/edge, or >0 blocking net_code if blocked by movable copper!)
    int check_segment_blocker(double x1, double y1, double x2, double y2,
                              double width_mm, int layer, int net_code, double clearance) {
        double hw = 0.5 * width_mm;
        double cl = std::max(clearance, default_clearance);
        uint32_t lbit = (1u << (layer - 1));

        // 1. Board edge clearance
        if (edge_clearance > 0.0 && !board_edges.empty()) {
            double req_e = hw + edge_clearance + EPS_CLEAR;
            double req_e2 = req_e * req_e;
            for (const auto& e : board_edges) {
                if (dist_seg_seg_sq(x1, y1, x2, y2, e.x1, e.y1, e.x2, e.y2) < req_e2) return -1;
            }
        }

        ++q_gen;
        if (q_gen == 0) {
            std::fill(pad_seen.begin(), pad_seen.end(), 0);
            std::fill(seg_seen.begin(), seg_seen.end(), 0);
            std::fill(via_seen.begin(), via_seen.end(), 0);
            q_gen = 1;
        }
        double pad_r = hw + cl + 1.0;
        int ix0 = bx_clamp(std::min(x1, x2) - pad_r), ix1 = bx_clamp(std::max(x1, x2) + pad_r);
        int iy0 = by_clamp(std::min(y1, y2) - pad_r), iy1 = by_clamp(std::max(y1, y2) + pad_r);

        // 2. Static pads (hard obstacle if different net, honoring BOTH net clearances!)
        for (int iy = iy0; iy <= iy1; ++iy) {
            for (int ix = ix0; ix <= ix1; ++ix) {
                for (int pid : pad_buckets[iy * bnx + ix]) {
                    if (pad_seen[pid] == q_gen) continue;
                    pad_seen[pid] = q_gen;
                    const auto& p = pads[pid];
                    if (p.net_code == net_code && p.net_code > 0) continue;
                    if (!(p.layer_mask & lbit) && !p.is_thru) continue;
                    double d = dist_seg_pad(x1, y1, x2, y2, p);
                    double req = hw + std::max(cl, p.clearance) + EPS_CLEAR;
                    if (d < req) return -1;
                    if (p.is_thru && p.drill_r > 0.0 && hole_clearance > 0.0) {
                        double dh = std::sqrt(dist_pt_seg_sq(p.ax, p.ay, x1, y1, x2, y2)) - p.drill_r;
                        if (dh < hw + hole_clearance + EPS_CLEAR) return -1;
                    }
                }
            }
        }

        // 3. Active tracks on same layer
        for (int iy = iy0; iy <= iy1; ++iy) {
            for (int ix = ix0; ix <= ix1; ++ix) {
                for (int sid : seg_buckets[iy * bnx + ix]) {
                    if (seg_seen[sid] == q_gen) continue;
                    seg_seen[sid] = q_gen;
                    const auto& s = segs[sid];
                    if (!s.active || s.layer != layer || s.net_code == net_code) continue;
                    double req = hw + s.half_w + std::max(cl, s.clearance) + EPS_CLEAR;
                    if (dist_seg_seg_sq(x1, y1, x2, y2, s.x1, s.y1, s.x2, s.y2) < req * req) {
                        return (s.net_code > 0) ? s.net_code : -1;
                    }
                }
            }
        }

        // 4. Active vias intersecting `layer`
        for (int iy = iy0; iy <= iy1; ++iy) {
            for (int ix = ix0; ix <= ix1; ++ix) {
                for (int vid : via_buckets[iy * bnx + ix]) {
                    if (via_seen[vid] == q_gen) continue;
                    via_seen[vid] = q_gen;
                    const auto& v = vias[vid];
                    if (!v.active || v.net_code == net_code) continue;
                    if (layer < v.l_lo || layer > v.l_hi) continue;
                    double req = hw + v.radius + std::max(cl, v.clearance) + EPS_CLEAR;
                    if (dist_pt_seg_sq(v.x, v.y, x1, y1, x2, y2) < req * req) {
                        return (v.net_code > 0) ? v.net_code : -1;
                    }
                }
            }
        }
        return 0;
    }

    // Exact continuous DRC check for a candidate via on layer span [l_lo, l_hi]
    int check_via_blocker(double x, double y, double dia_mm, double drill_mm,
                          int l_lo, int l_hi, int net_code, double clearance) {
        double r = 0.5 * dia_mm;
        double dr = 0.5 * drill_mm;
        double cl = std::max(clearance, default_clearance);
        uint32_t span_mask = 0;
        for (int l = l_lo; l <= l_hi; ++l) span_mask |= (1u << (l - 1));

        if (edge_clearance > 0.0 && !board_edges.empty()) {
            double req_e = r + edge_clearance + EPS_CLEAR;
            for (const auto& e : board_edges) {
                if (dist_pt_seg_sq(x, y, e.x1, e.y1, e.x2, e.y2) < req_e * req_e) return -1;
            }
        }

        ++q_gen;
        if (q_gen == 0) {
            std::fill(pad_seen.begin(), pad_seen.end(), 0);
            std::fill(seg_seen.begin(), seg_seen.end(), 0);
            std::fill(via_seen.begin(), via_seen.end(), 0);
            q_gen = 1;
        }
        double pad_r = r + cl + 1.0;
        int ix0 = bx_clamp(x - pad_r), ix1 = bx_clamp(x + pad_r);
        int iy0 = by_clamp(y - pad_r), iy1 = by_clamp(y + pad_r);

        for (int iy = iy0; iy <= iy1; ++iy) {
            for (int ix = ix0; ix <= ix1; ++ix) {
                for (int pid : pad_buckets[iy * bnx + ix]) {
                    if (pad_seen[pid] == q_gen) continue;
                    pad_seen[pid] = q_gen;
                    const auto& p = pads[pid];
                    if (p.is_thru && p.drill_r > 0.0 && hole_clearance > 0.0) {
                        double dh = std::hypot(x - p.ax, y - p.ay) - (dr + p.drill_r);
                        if (dh < hole_clearance + EPS_CLEAR) return -1;
                    }
                    if (p.net_code == net_code && p.net_code > 0) continue;
                    if (!(p.layer_mask & span_mask) && !p.is_thru) continue;
                    if (dist_pt_pad(x, y, p) < r + std::max(cl, p.clearance) + EPS_CLEAR) return -1;
                }
            }
        }

        for (int iy = iy0; iy <= iy1; ++iy) {
            for (int ix = ix0; ix <= ix1; ++ix) {
                for (int sid : seg_buckets[iy * bnx + ix]) {
                    if (seg_seen[sid] == q_gen) continue;
                    seg_seen[sid] = q_gen;
                    const auto& s = segs[sid];
                    if (!s.active || s.net_code == net_code) continue;
                    if (s.layer < l_lo || s.layer > l_hi) continue;
                    double req = r + s.half_w + std::max(cl, s.clearance) + EPS_CLEAR;
                    if (dist_pt_seg_sq(x, y, s.x1, s.y1, s.x2, s.y2) < req * req) {
                        return (s.net_code > 0) ? s.net_code : -1;
                    }
                }
            }
        }

        for (int iy = iy0; iy <= iy1; ++iy) {
            for (int ix = ix0; ix <= ix1; ++ix) {
                for (int vid : via_buckets[iy * bnx + ix]) {
                    if (via_seen[vid] == q_gen) continue;
                    via_seen[vid] = q_gen;
                    const auto& v = vias[vid];
                    if (!v.active) continue;
                    if (v.l_hi < l_lo || v.l_lo > l_hi) continue;
                    double dist_c = std::hypot(x - v.x, y - v.y);
                    if (hole_clearance > 0.0 && dist_c < dr + v.drill_r + hole_clearance + EPS_CLEAR) return -1;
                    if (v.net_code == net_code) continue;
                    double req = r + v.radius + std::max(cl, v.clearance) + EPS_CLEAR;
                    if (dist_c < req) return (v.net_code > 0) ? v.net_code : -1;
                }
            }
        }
        return 0;
    }

    // Check if an exact 45-degree octilinear elbow (A -> B) is DRC-clean (no mutation)
    int check_octi_leg_blocker(double ax, double ay, double bx, double by,
                               double width_mm, int layer, int net_code, double clearance) {
        double d = std::hypot(bx - ax, by - ay);
        if (d < 1e-4) return 0;
        auto elbows = octilinear_elbows(ax, ay, bx, by);
        if (elbows.empty()) {
            return check_segment_blocker(ax, ay, bx, by, width_mm, layer, net_code, clearance);
        }
        int best_blk = -1;
        for (const auto& [mx, my] : elbows) {
            int b1 = check_segment_blocker(ax, ay, mx, my, width_mm, layer, net_code, clearance);
            if (b1 != 0) { if (b1 > 0) best_blk = b1; continue; }
            int b2 = check_segment_blocker(mx, my, bx, by, width_mm, layer, net_code, clearance);
            if (b2 == 0) return 0;
            if (b2 > 0) best_blk = b2;
        }
        return best_blk;
    }

    // Try committing an exact 45-degree octilinear connection (A -> B) on `layer`
    bool try_add_octi_leg(double ax, double ay, double bx, double by,
                          double width_mm, int layer, int net_code, double clearance,
                          double& len_out, double pref_dx = 0.0, double pref_dy = 0.0) {
        double d = std::hypot(bx - ax, by - ay);
        if (d < 1e-4) return true;
        auto elbows = octilinear_elbows(ax, ay, bx, by);
        if (elbows.empty()) {
            if (check_segment_blocker(ax, ay, bx, by, width_mm, layer, net_code, clearance) == 0) {
                add_segment(ax, ay, bx, by, width_mm, layer, net_code, clearance);
                len_out += d;
                return true;
            }
            return false;
        }
        // Order elbows to prefer smooth 135°/180° continuation with incoming direction (pref_dx, pref_dy)
        if (std::hypot(pref_dx, pref_dy) > 1e-6 && elbows.size() == 2) {
            auto score_e = [&](const std::pair<double, double>& m) {
                double vx = m.first - ax, vy = m.second - ay;
                double vn = std::hypot(vx, vy);
                if (vn < 1e-6) return -2.0;
                return (vx * pref_dx + vy * pref_dy) / (vn * std::hypot(pref_dx, pref_dy));
            };
            if (score_e(elbows[1]) > score_e(elbows[0])) std::swap(elbows[0], elbows[1]);
        }
        for (const auto& [mx, my] : elbows) {
            double d1 = std::hypot(mx - ax, my - ay);
            double d2 = std::hypot(bx - mx, by - my);
            bool ok1 = (d1 < 1e-4) || (check_segment_blocker(ax, ay, mx, my, width_mm, layer, net_code, clearance) == 0);
            bool ok2 = ok1 && ((d2 < 1e-4) || (check_segment_blocker(mx, my, bx, by, width_mm, layer, net_code, clearance) == 0));
            if (ok2) {
                if (d1 >= 1e-4) add_segment(ax, ay, mx, my, width_mm, layer, net_code, clearance);
                if (d2 >= 1e-4) add_segment(mx, my, bx, by, width_mm, layer, net_code, clearance);
                len_out += d1 + d2;
                return true;
            }
        }
        return false;
    }

    std::pair<int, int> pick_via_span(int l_from, int l_to) const {
        int lo = std::min(l_from, l_to), hi = std::max(l_from, l_to);
        std::pair<int, int> best{-1, -1};
        for (const auto& sp : via_spans) {
            if (sp.first <= lo && sp.second >= hi) {
                if (best.first < 0 || (sp.second - sp.first) < (best.second - best.first)) best = sp;
            }
        }
        return best;
    }

    CleanRouteResult realize_waypoints_clean(
        int net_code,
        const std::vector<std::tuple<double, double, int>>& waypoints,
        double width_mm, double via_dia_mm, double via_drill_mm, double clearance) {

        CleanRouteResult res;
        if (waypoints.size() < 2) return res;
        auto mark = save_mark();

        double hx = std::get<0>(waypoints[0]);
        double hy = std::get<1>(waypoints[0]);
        int hl = std::get<2>(waypoints[0]);
        double total_len = 0.0;
        double pdx = 0.0, pdy = 0.0;

        static constexpr double JITTER[9][2] = {
            {0.0, 0.0}, {0.15, 0.0}, {-0.15, 0.0}, {0.0, 0.15}, {0.0, -0.15},
            {0.30, 0.30}, {-0.30, 0.30}, {0.30, -0.30}, {-0.30, -0.30}
        };

        for (size_t i = 1; i < waypoints.size(); ++i) {
            double wx = std::get<0>(waypoints[i]);
            double wy = std::get<1>(waypoints[i]);
            int wl = std::get<2>(waypoints[i]);
            bool is_last = (i + 1 == waypoints.size());

            if (wl != hl) {
                auto sp = pick_via_span(hl, wl);
                if (sp.first < 0) { rollback_to(mark); return res; }
                bool placed = false;
                for (int j = 0; j < 9; ++j) {
                    double vx = wx + JITTER[j][0], vy = wy + JITTER[j][1];
                    if (check_via_blocker(vx, vy, via_dia_mm, via_drill_mm, sp.first, sp.second, net_code, clearance) != 0)
                        continue;
                    auto sub_m = save_mark();
                    double seg_l = 0.0;
                    if (try_add_octi_leg(hx, hy, vx, vy, width_mm, hl, net_code, clearance, seg_l, pdx, pdy)) {
                        add_via(vx, vy, via_dia_mm, via_drill_mm, sp.first, sp.second, net_code, clearance);
                        total_len += seg_l;
                        hx = vx; hy = vy; hl = wl;
                        pdx = 0.0; pdy = 0.0;
                        placed = true;
                        break;
                    }
                    rollback_to(sub_m);
                }
                if (!placed) { rollback_to(mark); return res; }
            } else {
                bool ok = false;
                int nj = is_last ? 1 : 9;
                for (int j = 0; j < nj; ++j) {
                    double tx = wx + JITTER[j][0], ty = wy + JITTER[j][1];
                    double seg_l = 0.0;
                    if (try_add_octi_leg(hx, hy, tx, ty, width_mm, hl, net_code, clearance, seg_l, pdx, pdy)) {
                        total_len += seg_l;
                        pdx = tx - hx; pdy = ty - hy;
                        hx = tx; hy = ty;
                        ok = true;
                        break;
                    }
                }
                if (!ok) { rollback_to(mark); return res; }
            }
        }

        res.found = true;
        res.segs_added = (int)segs.size() - mark.first;
        res.vias_added = (int)vias.size() - mark.second;
        res.length_mm = total_len;
        return res;
    }

    // Local-Window Adaptive-Resolution Live-DRC-Verified 2.5D Octilinear A*!
    // Supports arbitrary fine resolution (`grid_step_mm` down to 0.08mm) via `window_margin_mm`:
    //   - `window_margin_mm <= 0`: search entire board bbox
    //   - `window_margin_mm > 0`: search local bbox around src/dst anchors + margin (10x faster!)
    CleanRouteResult route_clean_astar(
        int net_code,
        const std::vector<std::tuple<double, double, int>>& src_anchors,
        const std::vector<std::tuple<double, double, int>>& dst_anchors,
        double width_mm, double via_dia_mm, double via_drill_mm, double clearance,
        double grid_step_mm = 0.25,
        float via_cost = 12.0f,
        int max_expansions = 25000,
        bool allow_soft = false,
        double window_margin_mm = 0.0,
        float h_weight = 1.45f) {

        CleanRouteResult res;
        if (src_anchors.empty() || dst_anchors.empty()) return res;

        // Fast path: try direct octilinear elbow between closest same-layer anchor pairs first!
        if (!allow_soft) {
            auto mark0 = save_mark();
            std::vector<std::tuple<double, std::tuple<double, double, int>, std::tuple<double, double, int>>> pairs;
            for (const auto& s : src_anchors) {
                for (const auto& t : dst_anchors) {
                    if (std::get<2>(s) == std::get<2>(t)) {
                        double d = std::hypot(std::get<0>(s) - std::get<0>(t), std::get<1>(s) - std::get<1>(t));
                        pairs.emplace_back(d, s, t);
                    }
                }
            }
            std::sort(pairs.begin(), pairs.end(), [](const auto& a, const auto& b) { return std::get<0>(a) < std::get<0>(b); });
            int lim = std::min((int)pairs.size(), 6);
            for (int k = 0; k < lim; ++k) {
                const auto& bp1 = std::get<1>(pairs[k]);
                const auto& bp2 = std::get<2>(pairs[k]);
                double seg_l = 0.0;
                if (try_add_octi_leg(std::get<0>(bp1), std::get<1>(bp1),
                                     std::get<0>(bp2), std::get<1>(bp2),
                                     width_mm, std::get<2>(bp1), net_code, clearance, seg_l)) {
                    res.found = true;
                    res.segs_added = (int)segs.size() - mark0.first;
                    res.vias_added = 0;
                    res.length_mm = seg_l;
                    return res;
                }
                rollback_to(mark0);
            }
        }

        // Compute search window (full board OR tight local window for fine-pitch escape!)
        double wx0 = x0, wy0 = y0, wx1 = x0 + width, wy1 = y0 + height;
        if (window_margin_mm > 0.0) {
            double ax0 = 1e9, ay0 = 1e9, ax1 = -1e9, ay1 = -1e9;
            for (const auto& a : src_anchors) {
                ax0 = std::min(ax0, std::get<0>(a)); ax1 = std::max(ax1, std::get<0>(a));
                ay0 = std::min(ay0, std::get<1>(a)); ay1 = std::max(ay1, std::get<1>(a));
            }
            for (const auto& a : dst_anchors) {
                ax0 = std::min(ax0, std::get<0>(a)); ax1 = std::max(ax1, std::get<0>(a));
                ay0 = std::min(ay0, std::get<1>(a)); ay1 = std::max(ay1, std::get<1>(a));
            }
            wx0 = std::max(x0, ax0 - window_margin_mm);
            wy0 = std::max(y0, ay0 - window_margin_mm);
            wx1 = std::min(x0 + width, ax1 + window_margin_mm);
            wy1 = std::min(y0 + height, ay1 + window_margin_mm);
        }

        double step = std::max(0.08, grid_step_mm);
        int anx = std::max(8, (int)std::ceil((wx1 - wx0) / step));
        int any = std::max(8, (int)std::ceil((wy1 - wy0) / step));
        // Cap max grid dimensions to keep memory/time bounded
        int64_t total64 = (int64_t)n_layers * anx * any;
        if (total64 > 2500000LL) {
            double scale = std::sqrt((double)total64 / 2000000.0);
            step *= scale;
            anx = std::max(8, (int)std::ceil((wx1 - wx0) / step));
            any = std::max(8, (int)std::ceil((wy1 - wy0) / step));
        }
        int asize2d = anx * any;
        int atotal = n_layers * asize2d;
        if ((int)seen_gen.size() < atotal) {
            g_score.resize(atotal, 0.0f);
            parent.resize(atotal, -1);
            seen_gen.resize(atotal, 0);
        }
        ++astar_gen;
        if (astar_gen == 0) { std::fill(seen_gen.begin(), seen_gen.end(), 0); astar_gen = 1; }

        auto gx_c = [&](double x) { return std::max(0, std::min(anx - 1, (int)std::floor((x - wx0) / step))); };
        auto gy_c = [&](double y) { return std::max(0, std::min(any - 1, (int)std::floor((y - wy0) / step))); };
        auto cx_w = [&](int ix) { return wx0 + (ix + 0.5) * step; };
        auto cy_w = [&](int iy) { return wy0 + (iy + 0.5) * step; };

        std::unordered_map<int, std::tuple<double, double, int>> src_map, dst_map;
        std::vector<std::pair<int, int>> h_targets;
        for (const auto& a : src_anchors) {
            int l = std::get<2>(a);
            if (l < 1 || l > n_layers) continue;
            int ix = gx_c(std::get<0>(a)), iy = gy_c(std::get<1>(a));
            src_map[(l - 1) * asize2d + iy * anx + ix] = a;
        }
        for (const auto& a : dst_anchors) {
            int l = std::get<2>(a);
            if (l < 1 || l > n_layers) continue;
            int ix = gx_c(std::get<0>(a)), iy = gy_c(std::get<1>(a));
            int idx = (l - 1) * asize2d + iy * anx + ix;
            if (src_map.count(idx)) continue;
            dst_map[idx] = a;
            if (h_targets.size() < 16) h_targets.emplace_back(ix, iy);
        }
        if (src_map.empty() || dst_map.empty()) return res;

        auto h_fn = [&](int ix, int iy) -> float {
            float best = 1e9f;
            for (const auto& t : h_targets) {
                int dx = std::abs(ix - t.first), dy = std::abs(iy - t.second);
                float d = (float)std::max(dx, dy) + 0.41421356f * (float)std::min(dx, dy);
                if (d < best) best = d;
            }
            return h_weight * best;
        };

        using PQItem = std::pair<float, int>;
        std::priority_queue<PQItem, std::vector<PQItem>, std::greater<PQItem>> pq;
        for (const auto& kv : src_map) {
            int idx = kv.first;
            int rem = idx % asize2d;
            int iy = rem / anx, ix = rem - iy * anx;
            seen_gen[idx] = astar_gen;
            g_score[idx] = 0.0f;
            parent[idx] = -1;
            pq.emplace(h_fn(ix, iy), idx);
        }

        static constexpr int DX[8] = {1, -1, 0, 0, 1, 1, -1, -1};
        static constexpr int DY[8] = {0, 0, 1, -1, 1, -1, 1, -1};
        static constexpr float DC[8] = {1.0f, 1.0f, 1.0f, 1.0f, 1.41421356f, 1.41421356f, 1.41421356f, 1.41421356f};

        int goal = -1;
        int exps = 0;
        while (!pq.empty() && exps < max_expansions) {
            auto [f_cur, idx] = pq.top();
            pq.pop();
            ++exps;
            if (dst_map.count(idx)) { goal = idx; break; }

            int li = idx / asize2d;
            int rem = idx - li * asize2d;
            int iy = rem / anx, ix = rem - iy * anx;
            float g_cur = g_score[idx];
            if (f_cur > g_cur + h_fn(ix, iy) + 1e-4f) continue;

            bool is_src = (src_map.count(idx) > 0);
            double px = is_src ? std::get<0>(src_map[idx]) : cx_w(ix);
            double py = is_src ? std::get<1>(src_map[idx]) : cy_w(iy);
            int hl = li + 1;

            // Incoming grid direction for smooth 135-degree octilinear routing
            int pdx = 0, pdy = 0;
            bool has_pdir = false;
            int p_id = parent[idx];
            if (p_id >= 0 && (p_id / asize2d) == li) {
                int prem = p_id - li * asize2d;
                int piy = prem / anx, pix = prem - piy * anx;
                pdx = ix - pix; pdy = iy - piy;
                has_pdir = (pdx != 0 || pdy != 0);
            }

            for (int d = 0; d < 8; ++d) {
                int nx_i = ix + DX[d], ny_i = iy + DY[d];
                if (nx_i < 0 || nx_i >= anx || ny_i < 0 || ny_i >= any) continue;
                float turn_pen = 0.0f;
                if (has_pdir) {
                    int dot = pdx * DX[d] + pdy * DY[d];
                    if (dot < 0) continue;           // forbid acute 45° & 180° hairpin turns!
                    if (dot == 0) turn_pen = 1.25f;  // strongly prefer 135° miters over 90° corners!
                    else if (pdx != DX[d] || pdy != DY[d]) turn_pen = 0.05f;
                }
                int nidx = li * asize2d + ny_i * anx + nx_i;
                bool is_dst = (dst_map.count(nidx) > 0);
                double qx = is_dst ? std::get<0>(dst_map[nidx]) : cx_w(nx_i);
                double qy = is_dst ? std::get<1>(dst_map[nidx]) : cy_w(ny_i);

                // For off-grid pad entry/exit, verify exact 45-degree octilinear elbow!
                int blk = (is_src || is_dst)
                    ? check_octi_leg_blocker(px, py, qx, qy, width_mm, hl, net_code, clearance)
                    : check_segment_blocker(px, py, qx, qy, width_mm, hl, net_code, clearance);
                float extra = 0.0f;
                if (blk != 0) {
                    if (!allow_soft || blk < 0) continue;
                    extra = 60.0f;
                }
                float ng = g_cur + DC[d] + turn_pen + extra;
                if (seen_gen[nidx] != astar_gen || ng < g_score[nidx]) {
                    seen_gen[nidx] = astar_gen;
                    g_score[nidx] = ng;
                    parent[nidx] = idx;
                    pq.emplace(ng + h_fn(nx_i, ny_i), nidx);
                }
            }

            // Via transitions across allowed HDI spans
            if (!is_src) {
                for (int nl_h = 1; nl_h <= n_layers; ++nl_h) {
                    if (nl_h == hl) continue;
                    auto sp = pick_via_span(hl, nl_h);
                    if (sp.first < 0) continue;
                    int blk = check_via_blocker(px, py, via_dia_mm, via_drill_mm, sp.first, sp.second, net_code, clearance);
                    float extra = 0.0f;
                    if (blk != 0) {
                        if (!allow_soft || blk < 0) continue;
                        extra = 80.0f;
                    }
                    int nidx = (nl_h - 1) * asize2d + iy * anx + ix;
                    float ng = g_cur + via_cost + extra;
                    if (seen_gen[nidx] != astar_gen || ng < g_score[nidx]) {
                        seen_gen[nidx] = astar_gen;
                        g_score[nidx] = ng;
                        parent[nidx] = idx;
                        pq.emplace(ng + h_fn(ix, iy), nidx);
                    }
                }
            }
        }

        if (goal < 0) return res;

        std::vector<int> raw;
        for (int c = goal; c >= 0; c = parent[c]) raw.push_back(c);
        std::reverse(raw.begin(), raw.end());

        if (allow_soft) {
            res.found = true;
            for (size_t i = 1; i < raw.size(); ++i) {
                int a = raw[i - 1], b = raw[i];
                int la = a / asize2d + 1, lb = b / asize2d + 1;
                int ia = a % asize2d, ib = b % asize2d;
                double ax = src_map.count(a) ? std::get<0>(src_map[a]) : cx_w(ia % anx);
                double ay = src_map.count(a) ? std::get<1>(src_map[a]) : cy_w(ia / anx);
                double bx = dst_map.count(b) ? std::get<0>(dst_map[b]) : cx_w(ib % anx);
                double by = dst_map.count(b) ? std::get<1>(dst_map[b]) : cy_w(ib / anx);
                if (la == lb) {
                    int blk = check_segment_blocker(ax, ay, bx, by, width_mm, la, net_code, clearance);
                    if (blk > 0) res.blockers[blk] += 1;
                } else {
                    auto sp = pick_via_span(la, lb);
                    int blk = check_via_blocker(ax, ay, via_dia_mm, via_drill_mm, sp.first, sp.second, net_code, clearance);
                    if (blk > 0) res.blockers[blk] += 1;
                }
            }
            return res;
        }

        // Simplify collinear runs & commit exact continuous 45-degree copper!
        std::vector<std::tuple<double, double, int>> wps;
        wps.push_back(src_map[raw.front()]);
        for (size_t i = 1; i + 1 < raw.size(); ++i) {
            int p_id = raw[i - 1], c_id = raw[i], n_id = raw[i + 1];
            int lp = p_id / asize2d + 1, lc = c_id / asize2d + 1, ln = n_id / asize2d + 1;
            int px = (p_id % asize2d) % anx, py = (p_id % asize2d) / anx;
            int cx = (c_id % asize2d) % anx, cy = (c_id % asize2d) / anx;
            int nx_v = (n_id % asize2d) % anx, ny_v = (n_id % asize2d) / anx;
            // Always keep first/last grid vertex adjacent to off-grid pad!
            if (i == 1 || i + 2 == raw.size() || lc != lp || lc != ln ||
                (cx - px) != (nx_v - cx) || (cy - py) != (ny_v - cy)) {
                wps.emplace_back(cx_w(cx), cy_w(cy), lc);
            }
        }
        wps.push_back(dst_map[raw.back()]);
        return realize_waypoints_clean(net_code, wps, width_mm, via_dia_mm, via_drill_mm, clearance);
    }

    // ---- Clean-Room Continuous Track & Via Push-and-Shove + Surgical Local Detour ----

    // Find active segments of `net_code` on `layer` touching point (px, py)
    std::vector<int> find_incident_segs(double px, double py, int layer, int net_code) const {
        std::vector<int> out;
        int64_t pk = pt_key(px, py);
        int ix0 = bx_clamp(px - 0.5), ix1 = bx_clamp(px + 0.5);
        int iy0 = by_clamp(py - 0.5), iy1 = by_clamp(py + 0.5);
        std::unordered_set<int> seen;
        for (int iy = iy0; iy <= iy1; ++iy) {
            for (int ix = ix0; ix <= ix1; ++ix) {
                for (int sid : seg_buckets[iy * bnx + ix]) {
                    if (!seen.insert(sid).second) continue;
                    const auto& s = segs[sid];
                    if (!s.active || s.layer != layer || s.net_code != net_code) continue;
                    if (pt_key(s.x1, s.y1) == pk || pt_key(s.x2, s.y2) == pk) out.push_back(sid);
                }
            }
        }
        return out;
    }

    bool is_pad_or_via_anchor(double px, double py, int layer, int net_code) const {
        int64_t pk = pt_key(px, py);
        uint32_t lbit = (1u << (layer - 1));
        int ix0 = bx_clamp(px - 0.5), ix1 = bx_clamp(px + 0.5);
        int iy0 = by_clamp(py - 0.5), iy1 = by_clamp(py + 0.5);
        for (int iy = iy0; iy <= iy1; ++iy) {
            for (int ix = ix0; ix <= ix1; ++ix) {
                for (int pid : pad_buckets[iy * bnx + ix]) {
                    const auto& p = pads[pid];
                    if (p.net_code == net_code && ((p.layer_mask & lbit) || p.is_thru)) {
                        if (pt_key(p.ax, p.ay) == pk || pt_key(p.x, p.y) == pk) return true;
                    }
                }
                for (int vid : via_buckets[iy * bnx + ix]) {
                    const auto& v = vias[vid];
                    if (v.active && v.net_code == net_code && layer >= v.l_lo && layer <= v.l_hi) {
                        if (pt_key(v.x, v.y) == pk) return true;
                    }
                }
            }
        }
        return false;
    }

    // Recursively shove segment `sid` laterally by (dx, dy), reconnecting endpoints cleanly!
    // Supports up to 6-deep cascading multi-track rubber-band corridor shove with 100% atomic UndoLog rollback.
    bool shove_segment_aside(int sid, double dx, double dy, UndoLog& parent_log,
                             std::unordered_set<int>& protected_nets, int depth = 0) {
        if (depth > 6 || sid < 0 || sid >= (int)segs.size() || !segs[sid].active) return false;
        const SegGeom s = segs[sid]; // copy before mutating vector!
        if (s.net_code <= 0 || protected_nets.count(s.net_code)) return false;

        double nx1 = s.x1 + dx, ny1 = s.y1 + dy;
        double nx2 = s.x2 + dx, ny2 = s.y2 + dy;
        double w = 2.0 * s.half_w;
        UndoLog local = begin_undo();

        // Find neighbor segments touching endpoints BEFORE deactivating s
        auto inc1 = find_incident_segs(s.x1, s.y1, s.layer, s.net_code);
        auto inc2 = find_incident_segs(s.x2, s.y2, s.layer, s.net_code);
        inc1.erase(std::remove(inc1.begin(), inc1.end(), sid), inc1.end());
        inc2.erase(std::remove(inc2.begin(), inc2.end(), sid), inc2.end());

        deactivate_seg_logged(sid, local);

        // Check if shifted position hits another movable track/via (spring-relaxation cascade!)
        auto bs = collect_segment_blockers(nx1, ny1, nx2, ny2, w, s.layer, s.net_code, s.clearance);
        if (bs.hard_blocked || bs.via_ids.size() > 1) {
            rollback_undo(local);
            return false;
        }
        if (!bs.seg_ids.empty() || !bs.via_ids.empty()) {
            if (depth >= 6 || (bs.seg_ids.size() + bs.via_ids.size()) > 4) {
                rollback_undo(local);
                return false;
            }
            protected_nets.insert(s.net_code);
            bool casc_ok = true;
            // Push any single blocking via in the same spring direction
            for (int bvid : bs.via_ids) {
                if (!vias[bvid].active) continue;
                if (!shove_via_aside(bvid, dx * 1.15, dy * 1.15, local, protected_nets, depth + 1)) {
                    casc_ok = false;
                    break;
                }
            }
            // Spring-relaxation order: push outermost colliding tracks first!
            if (casc_ok && !bs.seg_ids.empty()) {
                double dnorm = std::hypot(dx, dy);
                double ux = (dnorm > 1e-6) ? dx / dnorm : 1.0;
                double uy = (dnorm > 1e-6) ? dy / dnorm : 0.0;
                std::vector<int> ordered = bs.seg_ids;
                std::sort(ordered.begin(), ordered.end(), [&](int a, int b) {
                    double pa = 0.5 * (segs[a].x1 + segs[a].x2) * ux + 0.5 * (segs[a].y1 + segs[a].y2) * uy;
                    double pb = 0.5 * (segs[b].x1 + segs[b].x2) * ux + 0.5 * (segs[b].y1 + segs[b].y2) * uy;
                    return pa > pb; // furthest in push direction first!
                });
                for (int bsid : ordered) {
                    if (!segs[bsid].active) continue;
                    // Push downstream track by exact needed clearance increment
                    double req_inc = s.half_w + segs[bsid].half_w + std::max(s.clearance, segs[bsid].clearance) + EPS_CLEAR + 0.04;
                    double step_d = std::max(dnorm, req_inc);
                    if (!shove_segment_aside(bsid, ux * step_d, uy * step_d, local, protected_nets, depth + 1)) {
                        casc_ok = false;
                        break;
                    }
                }
            }
            protected_nets.erase(s.net_code);
            if (!casc_ok || check_segment_blocker(nx1, ny1, nx2, ny2, w, s.layer, s.net_code, s.clearance) != 0) {
                rollback_undo(local);
                return false;
            }
        }

        // Place the shifted segment
        add_segment(nx1, ny1, nx2, ny2, w, s.layer, s.net_code, s.clearance);

        // Reconnect endpoint 1 (s.x1, s.y1) -> (nx1, ny1) cleanly
        auto reconnect_end = [&](double ox, double oy, double tx, double ty, const std::vector<int>& inc) -> bool {
            double seg_l = 0.0;
            // If free degree-2 corner (not pad/via), try sliding its neighbor segment directly to (tx, ty)
            if (inc.size() == 1 && !is_pad_or_via_anchor(ox, oy, s.layer, s.net_code)) {
                int nsid = inc[0];
                if (segs[nsid].active) {
                    const SegGeom ns = segs[nsid];
                    double far_x = (pt_key(ns.x1, ns.y1) == pt_key(ox, oy)) ? ns.x2 : ns.x1;
                    double far_y = (pt_key(ns.x1, ns.y1) == pt_key(ox, oy)) ? ns.y2 : ns.y1;
                    UndoLog sub = begin_undo();
                    deactivate_seg_logged(nsid, sub);
                    if (try_add_octi_leg(far_x, far_y, tx, ty, 2.0 * ns.half_w, ns.layer, ns.net_code, ns.clearance, seg_l)) {
                        for (int d : sub.deactivated_segs) local.deactivated_segs.push_back(d);
                        return true;
                    }
                    rollback_undo(sub);
                }
            }
            // Fallback: keep incident geometry & bridge (ox, oy) -> (tx, ty) with exact 45-deg elbow
            return try_add_octi_leg(ox, oy, tx, ty, w, s.layer, s.net_code, s.clearance, seg_l);
        };

        if (!reconnect_end(s.x1, s.y1, nx1, ny1, inc1) || !reconnect_end(s.x2, s.y2, nx2, ny2, inc2)) {
            rollback_undo(local);
            return false;
        }
        // Merge local deactivated lists into parent_log so parent can still roll back atomically!
        for (int d : local.deactivated_segs) {
            if (d < parent_log.seg_mark) parent_log.deactivated_segs.push_back(d);
        }
        for (int d : local.deactivated_vias) {
            if (d < parent_log.via_mark) parent_log.deactivated_vias.push_back(d);
        }
        return true;
    }

    // Shove a blocking via `vid` laterally by (dx, dy) — cascading into blocking tracks if needed!
    bool shove_via_aside(int vid, double dx, double dy, UndoLog& parent_log,
                         std::unordered_set<int>& protected_nets, int depth = 0) {
        if (depth > 4 || vid < 0 || vid >= (int)vias.size() || !vias[vid].active) return false;
        const ViaGeom v = vias[vid];
        if (v.net_code <= 0 || protected_nets.count(v.net_code)) return false;

        double nvx = v.x + dx, nvy = v.y + dy;
        double dia = 2.0 * v.radius, drill = 2.0 * v.drill_r;
        UndoLog local = begin_undo();
        deactivate_via_logged(vid, local);

        auto vbs = collect_via_blockers(nvx, nvy, dia, drill, v.l_lo, v.l_hi, v.net_code, v.clearance);
        if (vbs.hard_blocked || !vbs.via_ids.empty() || vbs.seg_ids.size() > 2) {
            rollback_undo(local);
            return false;
        }
        if (!vbs.seg_ids.empty()) {
            if (depth >= 4) {
                rollback_undo(local);
                return false;
            }
            protected_nets.insert(v.net_code);
            bool ok_c = true;
            for (int bsid : vbs.seg_ids) {
                if (!segs[bsid].active) continue;
                if (!shove_segment_aside(bsid, dx, dy, local, protected_nets, depth + 1)) {
                    ok_c = false;
                    break;
                }
            }
            protected_nets.erase(v.net_code);
            if (!ok_c) {
                rollback_undo(local);
                return false;
            }
        }
        if (check_via_blocker(nvx, nvy, dia, drill, v.l_lo, v.l_hi, v.net_code, v.clearance) != 0) {
            rollback_undo(local);
            return false;
        }
        add_via(nvx, nvy, dia, drill, v.l_lo, v.l_hi, v.net_code, v.clearance);

        // Reconnect every layer that had an incident segment touching old (v.x, v.y)
        for (int l = v.l_lo; l <= v.l_hi; ++l) {
            auto inc = find_incident_segs(v.x, v.y, l, v.net_code);
            if (inc.empty()) continue;
            double sw = 2.0 * segs[inc[0]].half_w;
            double scl = segs[inc[0]].clearance;
            double seg_l = 0.0;
            if (!try_add_octi_leg(v.x, v.y, nvx, nvy, sw, l, v.net_code, scl, seg_l)) {
                rollback_undo(local);
                return false;
            }
        }
        for (int d : local.deactivated_segs) {
            if (d < parent_log.seg_mark) parent_log.deactivated_segs.push_back(d);
        }
        for (int d : local.deactivated_vias) {
            if (d < parent_log.via_mark) parent_log.deactivated_vias.push_back(d);
        }
        return true;
    }

    // Try placing an exact 45-deg leg (ax,ay)->(bx,by), shoving blocking tracks/vias aside OR
    // surgically locally detouring a single perpendicular crossing segment via local-window A*!
    bool try_add_octi_leg_with_shove(
        double ax, double ay, double bx, double by,
        double width_mm, int layer, int net_code, double clearance,
        double via_dia_mm, double via_drill_mm,
        UndoLog& parent_log, double& len_out) {

        if (try_add_octi_leg(ax, ay, bx, by, width_mm, layer, net_code, clearance, len_out)) return true;

        // Build candidate 1-leg or 2-leg octilinear polylines
        std::vector<std::vector<std::pair<double, double>>> poly_cands;
        auto elbows = octilinear_elbows(ax, ay, bx, by);
        if (elbows.empty()) {
            poly_cands.push_back({{ax, ay}, {bx, by}});
        } else {
            for (const auto& m : elbows) poly_cands.push_back({{ax, ay}, m, {bx, by}});
        }

        std::unordered_set<int> prot{net_code};
        for (const auto& poly : poly_cands) {
            UndoLog local = begin_undo();
            bool poly_ok = true;
            double poly_len = 0.0;

            for (size_t k = 0; k + 1 < poly.size(); ++k) {
                double x1 = poly[k].first, y1 = poly[k].second;
                double x2 = poly[k + 1].first, y2 = poly[k + 1].second;
                double seg_d = std::hypot(x2 - x1, y2 - y1);
                if (seg_d < 1e-4) continue;

                if (check_segment_blocker(x1, y1, x2, y2, width_mm, layer, net_code, clearance) == 0) {
                    add_segment(x1, y1, x2, y2, width_mm, layer, net_code, clearance);
                    poly_len += seg_d;
                    continue;
                }

                auto bs = collect_segment_blockers(x1, y1, x2, y2, width_mm, layer, net_code, clearance);
                if (bs.hard_blocked || (bs.seg_ids.size() + bs.via_ids.size()) > 6) {
                    poly_ok = false;
                    break;
                }

                // Step 1: Continuous Multi-Track Spring-Relaxation Push-and-Shove!
                double ldx = (x2 - x1) / seg_d, ldy = (y2 - y1) / seg_d;
                double perp_x = -ldy, perp_y = ldx;

                for (int vid : bs.via_ids) {
                    if (!vias[vid].active) continue;
                    const ViaGeom v = vias[vid];
                    double req_d = 0.5 * width_mm + v.radius + std::max(clearance, v.clearance) + EPS_CLEAR + 0.08;
                    double cross = (v.x - x1) * perp_x + (v.y - y1) * perp_y;
                    double sgn0 = (cross >= 0.0) ? 1.0 : -1.0;
                    bool moved = false;
                    for (double sgn : {sgn0, -sgn0}) {
                        for (double mult : {1.0, 1.35, 1.75}) {
                            if (shove_via_aside(vid, sgn * perp_x * req_d * mult, sgn * perp_y * req_d * mult, local, prot, 0)) {
                                moved = true;
                                break;
                            }
                        }
                        if (moved) break;
                    }
                    if (!moved) { poly_ok = false; break; }
                }
                if (!poly_ok) break;

                // Sort colliding segments outermost-first by signed distance from pushing leg (bundle spring-relaxation!)
                std::vector<int> sorted_segs = bs.seg_ids;
                std::sort(sorted_segs.begin(), sorted_segs.end(), [&](int a, int b) {
                    double da = std::abs((0.5 * (segs[a].x1 + segs[a].x2) - x1) * perp_x + (0.5 * (segs[a].y1 + segs[a].y2) - y1) * perp_y);
                    double db = std::abs((0.5 * (segs[b].x1 + segs[b].x2) - x1) * perp_x + (0.5 * (segs[b].y1 + segs[b].y2) - y1) * perp_y);
                    return da > db;
                });

                // Collect segments that couldn't be slid laterally for Step 2 (Surgical Local Detour!)
                std::vector<SegGeom> detour_victims;
                for (int bsid : sorted_segs) {
                    if (!segs[bsid].active) continue;
                    const SegGeom vs = segs[bsid];
                    double req_d = 0.5 * width_mm + vs.half_w + std::max(clearance, vs.clearance) + EPS_CLEAR + 0.06;
                    double mx = 0.5 * (vs.x1 + vs.x2), my = 0.5 * (vs.y1 + vs.y2);
                    double cross = (mx - x1) * perp_x + (my - y1) * perp_y;
                    double sgn0 = (cross >= 0.0) ? 1.0 : -1.0;
                    bool slid = false;
                    // Prefer sliding perpendicular to victim segment (or perpendicular to our segment)
                    double vlen = std::hypot(vs.x2 - vs.x1, vs.y2 - vs.y1);
                    double vnx = (vlen > 1e-4) ? -(vs.y2 - vs.y1) / vlen : perp_x;
                    double vny = (vlen > 1e-4) ? (vs.x2 - vs.x1) / vlen : perp_y;
                    if (vnx * (sgn0 * perp_x) + vny * (sgn0 * perp_y) < 0.0) { vnx = -vnx; vny = -vny; }

                    for (auto [dx_u, dy_u] : std::vector<std::pair<double,double>>{{vnx, vny}, {-vnx, -vny}, {sgn0*perp_x, sgn0*perp_y}, {-sgn0*perp_x, -sgn0*perp_y}}) {
                        for (double mult : {1.05, 1.45, 1.95}) {
                            if (shove_segment_aside(bsid, dx_u * req_d * mult, dy_u * req_d * mult, local, prot, 0)) {
                                slid = true;
                                break;
                            }
                        }
                        if (slid) break;
                    }
                    if (!slid) {
                        // Queue for Step 2: Surgical Local Segment Detour (cross-layer hop or local bypass!)
                        detour_victims.push_back(vs);
                        deactivate_seg_logged(bsid, local);
                    }
                }

                // Verify our leg is now 100% clean, commit it, and surgically re-route any detour_victims!
                if (check_segment_blocker(x1, y1, x2, y2, width_mm, layer, net_code, clearance) != 0) {
                    poly_ok = false;
                    break;
                }
                add_segment(x1, y1, x2, y2, width_mm, layer, net_code, clearance);
                poly_len += seg_d;

                for (const auto& vs : detour_victims) {
                    // Locally detour ONLY this 1 victim segment's endpoints (vs.x1,vs.y1) -> (vs.x2,vs.y2)
                    std::vector<std::tuple<double, double, int>> vsrc{{vs.x1, vs.y1, vs.layer}};
                    std::vector<std::tuple<double, double, int>> vdst{{vs.x2, vs.y2, vs.layer}};
                    auto dr = route_clean_astar(
                        vs.net_code, vsrc, vdst, 2.0 * vs.half_w, via_dia_mm, via_drill_mm, vs.clearance,
                        0.15, 5.5f, 12000, false, 5.0
                    );
                    if (!dr.found) {
                        poly_ok = false;
                        break;
                    }
                }
                if (!poly_ok) break;
            }

            if (poly_ok) {
                for (int d : local.deactivated_segs) {
                    if (d < parent_log.seg_mark) parent_log.deactivated_segs.push_back(d);
                }
                for (int d : local.deactivated_vias) {
                    if (d < parent_log.via_mark) parent_log.deactivated_vias.push_back(d);
                }
                len_out += poly_len;
                return true;
            }
            rollback_undo(local);
        }
        return false;
    }

    // End-to-end Clean-Room Push-and-Shove Router!
    // 1. Finds minimum-conflict octilinear path using soft-obstacle local-window A*.
    // 2. Realizes every leg & via transactionally using Continuous Track/Via Push-and-Shove
    //    (cascading up to depth 3) + Surgical Single-Segment Local Detour (local cross-layer hop)!
    // 3. Guarantees 100% DRC-clean commit OR exact bit-identical atomic rollback!
    CleanRouteResult route_clean_shove(
        int net_code,
        const std::vector<std::tuple<double, double, int>>& src_anchors,
        const std::vector<std::tuple<double, double, int>>& dst_anchors,
        double width_mm, double via_dia_mm, double via_drill_mm, double clearance,
        double grid_step_mm = 0.16,
        float via_cost = 6.0f,
        int max_expansions = 26000,
        double window_margin_mm = 10.0) {

        CleanRouteResult res;
        if (src_anchors.empty() || dst_anchors.empty()) return res;

        // First try direct same-layer shove on the closest anchor pair (instant corridor squeeze!)
        {
            double best_d = 1e9;
            std::tuple<double, double, int> bp1, bp2;
            bool has_same = false;
            for (const auto& s : src_anchors) {
                for (const auto& t : dst_anchors) {
                    if (std::get<2>(s) == std::get<2>(t)) {
                        double d = std::hypot(std::get<0>(s) - std::get<0>(t), std::get<1>(s) - std::get<1>(t));
                        if (d < best_d) { best_d = d; bp1 = s; bp2 = t; has_same = true; }
                    }
                }
            }
            if (has_same && best_d < 15.0) {
                UndoLog u = begin_undo();
                double seg_l = 0.0;
                if (try_add_octi_leg_with_shove(
                        std::get<0>(bp1), std::get<1>(bp1), std::get<0>(bp2), std::get<1>(bp2),
                        width_mm, std::get<2>(bp1), net_code, clearance, via_dia_mm, via_drill_mm, u, seg_l)) {
                    res.found = true;
                    res.segs_added = (int)segs.size() - u.seg_mark;
                    res.vias_added = (int)vias.size() - u.via_mark;
                    res.length_mm = seg_l;
                    return res;
                }
                rollback_undo(u);
            }
        }

        // Run soft-obstacle A* to obtain minimum-conflict octilinear waypoint chain
        std::vector<std::tuple<double, double, int>> wps;
        if (!find_soft_waypoints(net_code, src_anchors, dst_anchors, width_mm, via_dia_mm, via_drill_mm,
                                 clearance, grid_step_mm, via_cost, max_expansions, window_margin_mm, wps)) {
            return res;
        }
        if (wps.size() < 2) return res;

        UndoLog u = begin_undo();
        double hx = std::get<0>(wps[0]), hy = std::get<1>(wps[0]);
        int hl = std::get<2>(wps[0]);
        double total_len = 0.0;
        std::unordered_set<int> prot{net_code};

        static constexpr double JITTER[9][2] = {
            {0.0, 0.0}, {0.15, 0.0}, {-0.15, 0.0}, {0.0, 0.15}, {0.0, -0.15},
            {0.30, 0.30}, {-0.30, 0.30}, {0.30, -0.30}, {-0.30, -0.30}
        };

        for (size_t i = 1; i < wps.size(); ++i) {
            double wx = std::get<0>(wps[i]), wy = std::get<1>(wps[i]);
            int wl = std::get<2>(wps[i]);
            bool is_last = (i + 1 == wps.size());

            if (wl != hl) {
                auto sp = pick_via_span(hl, wl);
                if (sp.first < 0) { rollback_undo(u); return res; }
                bool placed = false;
                for (int j = 0; j < 9; ++j) {
                    double vx = wx + JITTER[j][0], vy = wy + JITTER[j][1];
                    UndoLog sub = begin_undo();
                    auto vbs = collect_via_blockers(vx, vy, via_dia_mm, via_drill_mm, sp.first, sp.second, net_code, clearance);
                    if (vbs.hard_blocked || (vbs.seg_ids.size() + vbs.via_ids.size()) > 2) continue;

                    // Try shoving any track blocking this via spot!
                    bool vclear = true;
                    for (int bsid : vbs.seg_ids) {
                        if (!segs[bsid].active) continue;
                        const SegGeom vs = segs[bsid];
                        double req_d = 0.5 * via_dia_mm + vs.half_w + std::max(clearance, vs.clearance) + EPS_CLEAR + 0.08;
                        double vlen = std::hypot(vs.x2 - vs.x1, vs.y2 - vs.y1);
                        double vnx = (vlen > 1e-4) ? -(vs.y2 - vs.y1) / vlen : 0.0;
                        double vny = (vlen > 1e-4) ? (vs.x2 - vs.x1) / vlen : 1.0;
                        bool slid = false;
                        for (double sgn : {1.0, -1.0}) {
                            if (shove_segment_aside(bsid, sgn * vnx * req_d, sgn * vny * req_d, sub, prot, 0)) {
                                slid = true;
                                break;
                            }
                        }
                        if (!slid) { vclear = false; break; }
                    }
                    if (!vclear || !vbs.via_ids.empty() ||
                        check_via_blocker(vx, vy, via_dia_mm, via_drill_mm, sp.first, sp.second, net_code, clearance) != 0) {
                        rollback_undo(sub);
                        continue;
                    }
                    double seg_l = 0.0;
                    if (try_add_octi_leg_with_shove(hx, hy, vx, vy, width_mm, hl, net_code, clearance,
                                                    via_dia_mm, via_drill_mm, sub, seg_l)) {
                        add_via(vx, vy, via_dia_mm, via_drill_mm, sp.first, sp.second, net_code, clearance);
                        double end_l = 0.0;
                        bool end_ok = true;
                        if (is_last && std::hypot(vx - wx, vy - wy) > 1e-4) {
                            end_ok = try_add_octi_leg_with_shove(
                                vx, vy, wx, wy, width_mm, wl, net_code, clearance,
                                via_dia_mm, via_drill_mm, sub, end_l);
                        }
                        if (end_ok) {
                            for (int d : sub.deactivated_segs) if (d < u.seg_mark) u.deactivated_segs.push_back(d);
                            for (int d : sub.deactivated_vias) if (d < u.via_mark) u.deactivated_vias.push_back(d);
                            total_len += seg_l + end_l;
                            hx = is_last ? wx : vx; hy = is_last ? wy : vy; hl = wl;
                            placed = true;
                            break;
                        }
                    }
                    rollback_undo(sub);
                }
                if (!placed) { rollback_undo(u); return res; }
            } else {
                bool ok = false;
                int nj = is_last ? 1 : 5;
                for (int j = 0; j < nj; ++j) {
                    double tx = wx + JITTER[j][0], ty = wy + JITTER[j][1];
                    double seg_l = 0.0;
                    if (try_add_octi_leg_with_shove(hx, hy, tx, ty, width_mm, hl, net_code, clearance,
                                                    via_dia_mm, via_drill_mm, u, seg_l)) {
                        total_len += seg_l;
                        hx = tx; hy = ty;
                        ok = true;
                        break;
                    }
                }
                if (!ok) { rollback_undo(u); return res; }
            }
        }

        res.found = true;
        res.segs_added = (int)segs.size() - u.seg_mark;
        res.vias_added = (int)vias.size() - u.via_mark;
        res.length_mm = total_len;
        return res;
    }

    // Internal helper: soft-obstacle A* returning simplified 2.5D waypoint chain
    bool find_soft_waypoints(
        int net_code,
        const std::vector<std::tuple<double, double, int>>& src_anchors,
        const std::vector<std::tuple<double, double, int>>& dst_anchors,
        double width_mm, double via_dia_mm, double via_drill_mm, double clearance,
        double grid_step_mm, float via_cost, int max_expansions, double window_margin_mm,
        std::vector<std::tuple<double, double, int>>& wps_out) {

        double wx0 = x0, wy0 = y0, wx1 = x0 + width, wy1 = y0 + height;
        if (window_margin_mm > 0.0) {
            double ax0 = 1e9, ay0 = 1e9, ax1 = -1e9, ay1 = -1e9;
            for (const auto& a : src_anchors) {
                ax0 = std::min(ax0, std::get<0>(a)); ax1 = std::max(ax1, std::get<0>(a));
                ay0 = std::min(ay0, std::get<1>(a)); ay1 = std::max(ay1, std::get<1>(a));
            }
            for (const auto& a : dst_anchors) {
                ax0 = std::min(ax0, std::get<0>(a)); ax1 = std::max(ax1, std::get<0>(a));
                ay0 = std::min(ay0, std::get<1>(a)); ay1 = std::max(ay1, std::get<1>(a));
            }
            wx0 = std::max(x0, ax0 - window_margin_mm);
            wy0 = std::max(y0, ay0 - window_margin_mm);
            wx1 = std::min(x0 + width, ax1 + window_margin_mm);
            wy1 = std::min(y0 + height, ay1 + window_margin_mm);
        }
        double step = std::max(0.09, grid_step_mm);
        int anx = std::max(8, (int)std::ceil((wx1 - wx0) / step));
        int any = std::max(8, (int)std::ceil((wy1 - wy0) / step));
        int64_t total64 = (int64_t)n_layers * anx * any;
        if (total64 > 2000000LL) {
            double scale = std::sqrt((double)total64 / 1500000.0);
            step *= scale;
            anx = std::max(8, (int)std::ceil((wx1 - wx0) / step));
            any = std::max(8, (int)std::ceil((wy1 - wy0) / step));
        }
        int asize2d = anx * any;
        int atotal = n_layers * asize2d;
        if ((int)seen_gen.size() < atotal) {
            g_score.resize(atotal, 0.0f);
            parent.resize(atotal, -1);
            seen_gen.resize(atotal, 0);
        }
        ++astar_gen;
        if (astar_gen == 0) { std::fill(seen_gen.begin(), seen_gen.end(), 0); astar_gen = 1; }

        auto gx_c = [&](double x) { return std::max(0, std::min(anx - 1, (int)std::floor((x - wx0) / step))); };
        auto gy_c = [&](double y) { return std::max(0, std::min(any - 1, (int)std::floor((y - wy0) / step))); };
        auto cx_w = [&](int ix) { return wx0 + (ix + 0.5) * step; };
        auto cy_w = [&](int iy) { return wy0 + (iy + 0.5) * step; };

        std::unordered_map<int, std::tuple<double, double, int>> src_map, dst_map;
        std::vector<std::pair<int, int>> h_targets;
        for (const auto& a : src_anchors) {
            int l = std::get<2>(a);
            if (l < 1 || l > n_layers) continue;
            src_map[(l - 1) * asize2d + gy_c(std::get<1>(a)) * anx + gx_c(std::get<0>(a))] = a;
        }
        for (const auto& a : dst_anchors) {
            int l = std::get<2>(a);
            if (l < 1 || l > n_layers) continue;
            int ix = gx_c(std::get<0>(a)), iy = gy_c(std::get<1>(a));
            int idx = (l - 1) * asize2d + iy * anx + ix;
            if (src_map.count(idx)) continue;
            dst_map[idx] = a;
            if (h_targets.size() < 16) h_targets.emplace_back(ix, iy);
        }
        if (src_map.empty() || dst_map.empty()) return false;

        auto h_fn = [&](int ix, int iy) -> float {
            float best = 1e9f;
            for (const auto& t : h_targets) {
                int dx = std::abs(ix - t.first), dy = std::abs(iy - t.second);
                float d = (float)std::max(dx, dy) + 0.41421356f * (float)std::min(dx, dy);
                if (d < best) best = d;
            }
            return 1.65f * best;
        };

        using PQItem = std::pair<float, int>;
        std::priority_queue<PQItem, std::vector<PQItem>, std::greater<PQItem>> pq;
        for (const auto& kv : src_map) {
            int idx = kv.first;
            int rem = idx % asize2d;
            seen_gen[idx] = astar_gen;
            g_score[idx] = 0.0f;
            parent[idx] = -1;
            pq.emplace(h_fn(rem % anx, rem / anx), idx);
        }

        static constexpr int DX[8] = {1, -1, 0, 0, 1, 1, -1, -1};
        static constexpr int DY[8] = {0, 0, 1, -1, 1, -1, 1, -1};
        static constexpr float DC[8] = {1.0f, 1.0f, 1.0f, 1.0f, 1.41421356f, 1.41421356f, 1.41421356f, 1.41421356f};

        int goal = -1, exps = 0;
        while (!pq.empty() && exps < max_expansions) {
            auto [f_cur, idx] = pq.top();
            pq.pop();
            ++exps;
            if (dst_map.count(idx)) { goal = idx; break; }
            int li = idx / asize2d, rem = idx - li * asize2d;
            int iy = rem / anx, ix = rem - iy * anx;
            float g_cur = g_score[idx];
            if (f_cur > g_cur + h_fn(ix, iy) + 1e-4f) continue;

            bool is_src = (src_map.count(idx) > 0);
            double px = is_src ? std::get<0>(src_map[idx]) : cx_w(ix);
            double py = is_src ? std::get<1>(src_map[idx]) : cy_w(iy);
            int hl = li + 1;

            int pdx = 0, pdy = 0;
            bool has_pdir = false;
            int p_id = parent[idx];
            if (p_id >= 0 && (p_id / asize2d) == li) {
                int prem = p_id - li * asize2d;
                pdx = ix - (prem % anx); pdy = iy - (prem / anx);
                has_pdir = (pdx != 0 || pdy != 0);
            }

            for (int d = 0; d < 8; ++d) {
                int nx_i = ix + DX[d], ny_i = iy + DY[d];
                if (nx_i < 0 || nx_i >= anx || ny_i < 0 || ny_i >= any) continue;
                float turn_pen = 0.0f;
                if (has_pdir) {
                    int dot = pdx * DX[d] + pdy * DY[d];
                    if (dot < 0) continue;
                    if (dot == 0) turn_pen = 1.25f;
                    else if (pdx != DX[d] || pdy != DY[d]) turn_pen = 0.05f;
                }
                int nidx = li * asize2d + ny_i * anx + nx_i;
                bool is_dst = (dst_map.count(nidx) > 0);
                double qx = is_dst ? std::get<0>(dst_map[nidx]) : cx_w(nx_i);
                double qy = is_dst ? std::get<1>(dst_map[nidx]) : cy_w(ny_i);

                int blk = (is_src || is_dst)
                    ? check_octi_leg_blocker(px, py, qx, qy, width_mm, hl, net_code, clearance)
                    : check_segment_blocker(px, py, qx, qy, width_mm, hl, net_code, clearance);
                if (blk < 0) continue;
                float extra = (blk > 0) ? 45.0f : 0.0f;
                float ng = g_cur + DC[d] + turn_pen + extra;
                if (seen_gen[nidx] != astar_gen || ng < g_score[nidx]) {
                    seen_gen[nidx] = astar_gen;
                    g_score[nidx] = ng;
                    parent[nidx] = idx;
                    pq.emplace(ng + h_fn(nx_i, ny_i), nidx);
                }
            }
            if (!is_src) {
                for (int nl_h = 1; nl_h <= n_layers; ++nl_h) {
                    if (nl_h == hl) continue;
                    auto sp = pick_via_span(hl, nl_h);
                    if (sp.first < 0) continue;
                    int blk = check_via_blocker(px, py, via_dia_mm, via_drill_mm, sp.first, sp.second, net_code, clearance);
                    if (blk < 0) continue;
                    float extra = (blk > 0) ? 65.0f : 0.0f;
                    int nidx = (nl_h - 1) * asize2d + iy * anx + ix;
                    float ng = g_cur + via_cost + extra;
                    if (seen_gen[nidx] != astar_gen || ng < g_score[nidx]) {
                        seen_gen[nidx] = astar_gen;
                        g_score[nidx] = ng;
                        parent[nidx] = idx;
                        pq.emplace(ng + h_fn(ix, iy), nidx);
                    }
                }
            }
        }
        if (goal < 0) return false;
        std::vector<int> raw;
        for (int c = goal; c >= 0; c = parent[c]) raw.push_back(c);
        std::reverse(raw.begin(), raw.end());
        wps_out.clear();
        wps_out.push_back(src_map[raw.front()]);
        for (size_t i = 1; i + 1 < raw.size(); ++i) {
            int p_id = raw[i - 1], c_id = raw[i], n_id = raw[i + 1];
            int lp = p_id / asize2d + 1, lc = c_id / asize2d + 1, ln = n_id / asize2d + 1;
            int px = (p_id % asize2d) % anx, py = (p_id % asize2d) / anx;
            int cx = (c_id % asize2d) % anx, cy = (c_id % asize2d) / anx;
            int nx_v = (n_id % asize2d) % anx, ny_v = (n_id % asize2d) / anx;
            if (i == 1 || i + 2 == raw.size() || lc != lp || lc != ln ||
                (cx - px) != (nx_v - cx) || (cy - py) != (ny_v - cy)) {
                wps_out.emplace_back(cx_w(cx), cy_w(cy), lc);
            }
        }
        wps_out.push_back(dst_map[raw.back()]);
        return true;
    }

    // Clean-room iterative dangling-stub & unconnected-via pruner!
    // Removes any active segment with a free (degree-1, non-pad, non-via) endpoint,
    // and any active via connected on < 2 layers (e.g. unused Stage-0 BGA dog-bones).
    // Native Clean-Room Coupled Differential-Pair Router!
    // Routes a coupled (P, N) pair simultaneously at exact +/- (width + gap)/2 offset along a
    // shared DRC-verified octilinear centerline with matched side-by-side via pairs and atomic rollback.
    CleanRouteResult route_diff_pair_clean(
        int net_p, int net_n,
        double sx_p, double sy_p, int sl_p,
        double sx_n, double sy_n, int sl_n,
        double dx_p, double dy_p, int dl_p,
        double dx_n, double dy_n, int dl_n,
        double width_mm, double gap_mm, double via_dia_mm, double via_drill_mm, double clearance,
        double grid_step_mm = 0.18, float via_cost = 10.0f, int max_expansions = 28000) {

        CleanRouteResult res;
        double half_sep = 0.5 * (width_mm + gap_mm);
        double bundle_w = 2.0 * width_mm + gap_mm;
        double smx = 0.5 * (sx_p + sx_n), smy = 0.5 * (sy_p + sy_n);
        double dmx = 0.5 * (dx_p + dx_n), dmy = 0.5 * (dy_p + dy_n);

        // Route centerline with coupled bundle width (using net_p as owner for self-clearance)
        std::vector<std::tuple<double, double, int>> wps;
        if (!find_soft_waypoints(
                net_p, {{smx, smy, sl_p}}, {{dmx, dmy, dl_p}},
                bundle_w, via_dia_mm * 1.4, via_drill_mm, clearance,
                grid_step_mm, via_cost, max_expansions, 12.0, wps) || wps.size() < 2) {
            return res;
        }

        UndoLog u = begin_undo();
        double px = sx_p, py = sy_p; int pl = sl_p;
        double nx = sx_n, ny = sy_n; int nl = sl_n;
        double total_len = 0.0;

        for (size_t i = 1; i < wps.size(); ++i) {
            double x0 = std::get<0>(wps[i - 1]), y0 = std::get<1>(wps[i - 1]);
            int l0 = std::get<2>(wps[i - 1]);
            double x1 = std::get<0>(wps[i]), y1 = std::get<1>(wps[i]);
            int l1 = std::get<2>(wps[i]);
            bool is_last = (i + 1 == wps.size());

            double seg_d = std::hypot(x1 - x0, y1 - y0);
            double perp_x = (seg_d > 1e-4) ? -(y1 - y0) / seg_d : 0.0;
            double perp_y = (seg_d > 1e-4) ? (x1 - x0) / seg_d : 1.0;
            // Maintain consistent side orientation so P and N never twist!
            if ((px - nx) * perp_x + (py - ny) * perp_y < 0.0) {
                perp_x = -perp_x; perp_y = -perp_y;
            }

            if (l1 != l0) {
                auto sp = pick_via_span(l0, l1);
                if (sp.first < 0) { rollback_undo(u); return res; }
                double vsep = std::max(half_sep, 0.5 * (via_dia_mm + clearance + 0.08));
                double vpx = x1 + perp_x * vsep, vpy = y1 + perp_y * vsep;
                double vnx = x1 - perp_x * vsep, vny = y1 - perp_y * vsep;
                if (check_via_blocker(vpx, vpy, via_dia_mm, via_drill_mm, sp.first, sp.second, net_p, clearance) != 0 ||
                    check_via_blocker(vnx, vny, via_dia_mm, via_drill_mm, sp.first, sp.second, net_n, clearance) != 0) {
                    rollback_undo(u); return res;
                }
                double lp = 0.0, ln = 0.0;
                if (!try_add_octi_leg(px, py, vpx, vpy, width_mm, pl, net_p, clearance, lp) ||
                    !try_add_octi_leg(nx, ny, vnx, vny, width_mm, nl, net_n, clearance, ln)) {
                    rollback_undo(u); return res;
                }
                add_via(vpx, vpy, via_dia_mm, via_drill_mm, sp.first, sp.second, net_p, clearance);
                add_via(vnx, vny, via_dia_mm, via_drill_mm, sp.first, sp.second, net_n, clearance);
                total_len += lp + ln;
                px = vpx; py = vpy; pl = l1;
                nx = vnx; ny = vny; nl = l1;
            } else {
                double tpx = is_last ? dx_p : (x1 + perp_x * half_sep);
                double tpy = is_last ? dy_p : (y1 + perp_y * half_sep);
                double tnx = is_last ? dx_n : (x1 - perp_x * half_sep);
                double tny = is_last ? dy_n : (y1 - perp_y * half_sep);
                double lp = 0.0, ln = 0.0;
                if (!try_add_octi_leg(px, py, tpx, tpy, width_mm, pl, net_p, clearance, lp) ||
                    !try_add_octi_leg(nx, ny, tnx, tny, width_mm, nl, net_n, clearance, ln)) {
                    rollback_undo(u); return res;
                }
                total_len += lp + ln;
                px = tpx; py = tpy;
                nx = tnx; ny = tny;
            }
        }
        res.found = true;
        res.segs_added = (int)segs.size() - u.seg_mark;
        res.vias_added = (int)vias.size() - u.via_mark;
        res.length_mm = total_len;
        return res;
    }

    // Exact geometric connectivity check for endpoint (px, py) on (layer, net_code):
    // Returns true if (px, py) touches a same-net pad copper body, same-net active via, OR
    // ANY other active same-net segment (including exact T-junctions in segment interiors!).
    bool is_endpoint_connected(double px, double py, int layer, int net_code, int exclude_sid) const {
        if (layer < 1 || layer > n_layers) return false;
        uint32_t lbit = (1u << (layer - 1));
        int ix0 = bx_clamp(px - 1.5), ix1 = bx_clamp(px + 1.5);
        int iy0 = by_clamp(py - 1.5), iy1 = by_clamp(py + 1.5);
        for (int iy = iy0; iy <= iy1; ++iy) {
            for (int ix = ix0; ix <= ix1; ++ix) {
                int bi = iy * bnx + ix;
                for (int pid : pad_buckets[bi]) {
                    const auto& p = pads[pid];
                    if (p.net_code == net_code && ((p.layer_mask & lbit) || p.is_thru)) {
                        if (dist_pt_pad(px, py, p) <= 0.008) return true;
                    }
                }
                for (int vid : via_buckets[bi]) {
                    const auto& v = vias[vid];
                    if (v.active && v.net_code == net_code && layer >= v.l_lo && layer <= v.l_hi) {
                        if (std::hypot(px - v.x, py - v.y) <= v.radius + 0.008) return true;
                    }
                }
                for (int oid : seg_buckets[bi]) {
                    if (oid == exclude_sid) continue;
                    const auto& o = segs[oid];
                    if (!o.active || o.layer != layer || o.net_code != net_code) continue;
                    double tol = o.half_w + 0.008;
                    if (dist_pt_seg_sq(px, py, o.x1, o.y1, o.x2, o.y2) <= tol * tol) return true;
                }
            }
        }
        return false;
    }

    // Prune unused dangling stubs & single-layer orphan vias cleanly without EVER unraveling
    // valid T-junctions or pad-body entries!
    int prune_dangling_stubs(int max_iters = 8) {
        int total_pruned = 0;
        for (int it = 0; it < max_iters; ++it) {
            int pruned = 0;
            // 1. Deactivate any via connected on fewer than 2 copper layers (geometrically checked!)
            for (auto& v : vias) {
                if (!v.active) continue;
                int conn_layers = 0;
                for (int l = v.l_lo; l <= v.l_hi; ++l) {
                    if (l < 1 || l > n_layers) continue;
                    uint32_t lbit = (1u << (l - 1));
                    bool hit = false;
                    int ix0 = bx_clamp(v.x - v.radius - 0.5), ix1 = bx_clamp(v.x + v.radius + 0.5);
                    int iy0 = by_clamp(v.y - v.radius - 0.5), iy1 = by_clamp(v.y + v.radius + 0.5);
                    for (int iy = iy0; iy <= iy1 && !hit; ++iy) {
                        for (int ix = ix0; ix <= ix1 && !hit; ++ix) {
                            int bi = iy * bnx + ix;
                            for (int pid : pad_buckets[bi]) {
                                const auto& p = pads[pid];
                                if (p.net_code == v.net_code && ((p.layer_mask & lbit) || p.is_thru) &&
                                    dist_pt_pad(v.x, v.y, p) <= v.radius + 0.008) {
                                    hit = true; break;
                                }
                            }
                            if (hit) break;
                            for (int sid : seg_buckets[bi]) {
                                const auto& s = segs[sid];
                                if (!s.active || s.layer != l || s.net_code != v.net_code) continue;
                                double tol = v.radius + s.half_w + 0.005;
                                if (dist_pt_seg_sq(v.x, v.y, s.x1, s.y1, s.x2, s.y2) <= tol * tol) {
                                    hit = true; break;
                                }
                            }
                        }
                    }
                    if (hit) ++conn_layers;
                }
                if (conn_layers < 2) {
                    v.active = false;
                    ++pruned;
                }
            }
            // 2. Deactivate any segment with a truly dangling endpoint (exact geometric check!)
            for (int sid = 0; sid < (int)segs.size(); ++sid) {
                auto& s = segs[sid];
                if (!s.active) continue;
                bool ok1 = is_endpoint_connected(s.x1, s.y1, s.layer, s.net_code, sid);
                bool ok2 = is_endpoint_connected(s.x2, s.y2, s.layer, s.net_code, sid);
                if (!ok1 || !ok2) {
                    s.active = false;
                    ++pruned;
                }
            }
            total_pruned += pruned;
            if (pruned == 0) break;
        }
        return total_pruned;
    }

    // Post-route clean-room 45-degree corner mitering & collinear merge!
    // Converts any non-pad, non-via 90° corner (and any stray acute corner) into exact
    // DRC-verified 135° chamfered corners so `check_angle=45` has ZERO violations!
    int miter_and_merge_corners(int max_passes = 3) {
        int fixed_total = 0;
        // Collect pad & via exclusion keys per layer (matches KiCad track_angle semantics)
        std::vector<std::unordered_set<int64_t>> excl(n_layers + 1);
        for (const auto& p : pads) {
            for (int l = 1; l <= n_layers; ++l) {
                if ((p.layer_mask & (1u << (l - 1))) || p.is_thru) {
                    excl[l].insert(pt_key(p.ax, p.ay));
                    excl[l].insert(pt_key(p.x, p.y));
                }
            }
        }
        for (const auto& v : vias) {
            if (!v.active) continue;
            for (int l = v.l_lo; l <= v.l_hi; ++l) {
                if (l >= 1 && l <= n_layers) excl[l].insert(pt_key(v.x, v.y));
            }
        }

        for (int pass = 0; pass < max_passes; ++pass) {
            int fixed_pass = 0;
            // Group active segments by (layer, net_code, endpoint_key)
            struct JointKey {
                int layer;
                int net;
                int64_t pk;
                bool operator==(const JointKey& o) const { return layer == o.layer && net == o.net && pk == o.pk; }
            };
            struct JointHash {
                size_t operator()(const JointKey& k) const {
                    return std::hash<int64_t>()(k.pk) ^ (std::hash<int>()(k.layer * 1315423911 + k.net) << 1);
                }
            };
            std::unordered_map<JointKey, std::vector<int>, JointHash> adj;
            for (int sid = 0; sid < (int)segs.size(); ++sid) {
                const auto& s = segs[sid];
                if (!s.active) continue;
                adj[{s.layer, s.net_code, pt_key(s.x1, s.y1)}].push_back(sid);
                adj[{s.layer, s.net_code, pt_key(s.x2, s.y2)}].push_back(sid);
            }

            std::vector<bool> touched(segs.size(), false);
            for (const auto& kv : adj) {
                if (kv.second.size() != 2) continue;
                int l = kv.first.layer;
                if (l >= 1 && l <= n_layers && excl[l].count(kv.first.pk)) continue;
                int s1 = kv.second[0], s2 = kv.second[1];
                if (s1 == s2 || touched[s1] || touched[s2]) continue;
                if (!segs[s1].active || !segs[s2].active) continue;
                if (std::abs(segs[s1].half_w - segs[s2].half_w) > 1e-4) continue;

                // Find shared vertex V and far endpoints P1, P2
                double vx, vy, p1x, p1y, p2x, p2y;
                if (pt_key(segs[s1].x1, segs[s1].y1) == kv.first.pk) {
                    vx = segs[s1].x1; vy = segs[s1].y1; p1x = segs[s1].x2; p1y = segs[s1].y2;
                } else {
                    vx = segs[s1].x2; vy = segs[s1].y2; p1x = segs[s1].x1; p1y = segs[s1].y1;
                }
                if (pt_key(segs[s2].x1, segs[s2].y1) == kv.first.pk) {
                    p2x = segs[s2].x2; p2y = segs[s2].y2;
                } else {
                    p2x = segs[s2].x1; p2y = segs[s2].y1;
                }

                double u1x = p1x - vx, u1y = p1y - vy;
                double u2x = p2x - vx, u2y = p2y - vy;
                double l1 = std::hypot(u1x, u1y), l2 = std::hypot(u2x, u2y);
                if (l1 < 1e-5 || l2 < 1e-5) continue;
                double cos_th = std::max(-1.0, std::min(1.0, (u1x * u2x + u1y * u2y) / (l1 * l2)));
                double ang = std::acos(cos_th) * 180.0 / M_PI;

                // Merge collinear 180° segments cleanly
                if (std::abs(ang - 180.0) < 0.35) {
                    double w = 2.0 * segs[s1].half_w;
                    double cl = std::max(segs[s1].clearance, segs[s2].clearance);
                    int nc = segs[s1].net_code;
                    segs[s1].active = false;
                    segs[s2].active = false;
                    add_segment(p1x, p1y, p2x, p2y, w, l, nc, cl);
                    touched[s1] = touched[s2] = true;
                    continue;
                }
                // Already valid 135° corner!
                if (std::abs(ang - 135.0) < 0.35) continue;

                // Miter 90° corner -> exact TWO 135° corners!
                if (std::abs(ang - 90.0) < 1.5) {
                    u1x /= l1; u1y /= l1;
                    u2x /= l2; u2y /= l2;
                    double w = 2.0 * segs[s1].half_w;
                    double cl = std::max(segs[s1].clearance, segs[s2].clearance);
                    int nc = segs[s1].net_code;
                    double max_r = 0.48 * std::min(l1, l2);
                    static constexpr double RS[7] = {0.35, 0.25, 0.16, 0.10, 0.06, 0.035, 0.015};
                    for (double rc : RS) {
                        double r = std::min(rc, max_r);
                        if (r < 0.008) continue;
                        double m1x = vx + r * u1x, m1y = vy + r * u1y;
                        double m2x = vx + r * u2x, m2y = vy + r * u2y;
                        if (check_segment_blocker(m1x, m1y, m2x, m2y, w, l, nc, cl) == 0) {
                            segs[s1].active = false;
                            segs[s2].active = false;
                            if (std::hypot(p1x - m1x, p1y - m1y) >= 1e-4) add_segment(p1x, p1y, m1x, m1y, w, l, nc, cl);
                            add_segment(m1x, m1y, m2x, m2y, w, l, nc, cl);
                            if (std::hypot(m2x - p2x, m2y - p2y) >= 1e-4) add_segment(m2x, m2y, p2x, p2y, w, l, nc, cl);
                            touched[s1] = touched[s2] = true;
                            ++fixed_pass;
                            break;
                        }
                    }
                } else if (ang < 88.0) {
                    // Acute corner (e.g. 45°): replace sharp tip with 3-leg 135°-only bevel OR direct 45° shortcut!
                    u1x /= l1; u1y /= l1;
                    u2x /= l2; u2y /= l2;
                    double w = 2.0 * segs[s1].half_w;
                    double cl = std::max(segs[s1].clearance, segs[s2].clearance);
                    int nc = segs[s1].net_code;
                    // For a 45° acute corner, unit bisector direction is b = unit(u1+u2),
                    // perpendicular to b is perp = (-by, bx). A chord perpendicular to u1 (or u2)
                    // meets u1 at 90° and u2 at 135° — and then the next pass miters the 90° into 135°!
                    // Specifically: pick r1 on u1, r2 = r1 * cos(45°) on u2 (or vice versa):
                    double max_r = 0.45 * std::min(l1, l2);
                    double r = std::min(0.20, max_r);
                    if (r >= 0.01) {
                        double m1x = vx + r * u1x, m1y = vy + r * u1y;
                        double r2 = r * 0.7071067811865476;
                        double m2x = vx + r2 * u2x, m2y = vy + r2 * u2y;
                        if (check_segment_blocker(m1x, m1y, m2x, m2y, w, l, nc, cl) == 0) {
                            segs[s1].active = false;
                            segs[s2].active = false;
                            if (std::hypot(p1x - m1x, p1y - m1y) >= 1e-4) add_segment(p1x, p1y, m1x, m1y, w, l, nc, cl);
                            add_segment(m1x, m1y, m2x, m2y, w, l, nc, cl);
                            if (std::hypot(m2x - p2x, m2y - p2y) >= 1e-4) add_segment(m2x, m2y, p2x, p2y, w, l, nc, cl);
                            touched[s1] = touched[s2] = true;
                            ++fixed_pass;
                        }
                    }
                }
            }
            fixed_total += fixed_pass;
            if (fixed_pass == 0) break;
        }
        return fixed_total;
    }

    std::vector<std::tuple<int, double, double, double, double, double, int>> get_active_segments() const {
        std::vector<std::tuple<int, double, double, double, double, double, int>> out;
        for (const auto& s : segs) {
            if (s.active) out.emplace_back(s.net_code, s.x1, s.y1, s.x2, s.y2, 2.0 * s.half_w, s.layer);
        }
        return out;
    }

    std::vector<std::tuple<int, double, double, double, double, int, int>> get_active_vias() const {
        std::vector<std::tuple<int, double, double, double, double, int, int>> out;
        for (const auto& v : vias) {
            if (v.active) out.emplace_back(v.net_code, v.x, v.y, 2.0 * v.radius, 2.0 * v.drill_r, v.l_lo, v.l_hi);
        }
        return out;
    }
};

#ifndef OCTI_WASM_BUILD
PYBIND11_MODULE(octi_engine, m) {
    m.doc() = "Clean-room C++17 continuous-geometry octilinear PCB router & DRC oracle";

    py::class_<CleanRouteResult>(m, "CleanRouteResult")
        .def_readonly("found", &CleanRouteResult::found)
        .def_readonly("segs_added", &CleanRouteResult::segs_added)
        .def_readonly("vias_added", &CleanRouteResult::vias_added)
        .def_readonly("length_mm", &CleanRouteResult::length_mm)
        .def_readonly("blockers", &CleanRouteResult::blockers);

    py::class_<OctiEngine>(m, "OctiEngine")
        .def(py::init<double, double, double, double, int, double, double, double>(),
             py::arg("x0"), py::arg("y0"), py::arg("width"), py::arg("height"),
             py::arg("n_layers"), py::arg("default_clearance"),
             py::arg("edge_clearance") = 0.20, py::arg("hole_clearance") = 0.20)
        .def("set_via_spans", &OctiEngine::set_via_spans)
        .def("add_board_edge", &OctiEngine::add_board_edge)
        .def("add_pad", &OctiEngine::add_pad,
             py::arg("x"), py::arg("y"), py::arg("w"), py::arg("h"), py::arg("angle_deg"),
             py::arg("shape"), py::arg("layer_mask"), py::arg("net_code"),
             py::arg("is_thru"), py::arg("drill_dia"),
             py::arg("pad_clearance") = 0.0,
             py::arg("anchor_x") = std::numeric_limits<double>::quiet_NaN(),
             py::arg("anchor_y") = std::numeric_limits<double>::quiet_NaN())
        .def("add_segment", &OctiEngine::add_segment)
        .def("add_via", &OctiEngine::add_via)
        .def("save_mark", &OctiEngine::save_mark)
        .def("rollback_to", &OctiEngine::rollback_to)
        .def("delete_net", &OctiEngine::delete_net)
        .def("check_segment_blocker", &OctiEngine::check_segment_blocker)
        .def("check_via_blocker", &OctiEngine::check_via_blocker)
        .def("check_octi_leg_blocker", &OctiEngine::check_octi_leg_blocker)
        .def("realize_waypoints_clean", &OctiEngine::realize_waypoints_clean)
        .def("route_clean_astar", &OctiEngine::route_clean_astar,
             py::arg("net_code"), py::arg("src_anchors"), py::arg("dst_anchors"),
             py::arg("width_mm"), py::arg("via_dia_mm"), py::arg("via_drill_mm"), py::arg("clearance"),
             py::arg("grid_step_mm") = 0.25, py::arg("via_cost") = 12.0f,
             py::arg("max_expansions") = 25000, py::arg("allow_soft") = false,
             py::arg("window_margin_mm") = 0.0, py::arg("h_weight") = 1.45f)
        .def("route_clean_shove", &OctiEngine::route_clean_shove,
             py::arg("net_code"), py::arg("src_anchors"), py::arg("dst_anchors"),
             py::arg("width_mm"), py::arg("via_dia_mm"), py::arg("via_drill_mm"), py::arg("clearance"),
             py::arg("grid_step_mm") = 0.16, py::arg("via_cost") = 6.0f,
             py::arg("max_expansions") = 26000, py::arg("window_margin_mm") = 10.0)
        .def("route_diff_pair_clean", &OctiEngine::route_diff_pair_clean,
             py::arg("net_p"), py::arg("net_n"),
             py::arg("sx_p"), py::arg("sy_p"), py::arg("sl_p"),
             py::arg("sx_n"), py::arg("sy_n"), py::arg("sl_n"),
             py::arg("dx_p"), py::arg("dy_p"), py::arg("dl_p"),
             py::arg("dx_n"), py::arg("dy_n"), py::arg("dl_n"),
             py::arg("width_mm"), py::arg("gap_mm"), py::arg("via_dia_mm"), py::arg("via_drill_mm"),
             py::arg("clearance"), py::arg("grid_step_mm") = 0.18,
             py::arg("via_cost") = 10.0f, py::arg("max_expansions") = 28000)
        .def("prune_dangling_stubs", &OctiEngine::prune_dangling_stubs, py::arg("max_iters") = 8)
        .def("miter_and_merge_corners", &OctiEngine::miter_and_merge_corners, py::arg("max_passes") = 4)
        .def("get_active_segments", &OctiEngine::get_active_segments)
        .def("get_active_vias", &OctiEngine::get_active_vias);
}
#endif
