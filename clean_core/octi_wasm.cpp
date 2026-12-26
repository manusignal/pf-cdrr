// octi_wasm.cpp — Embind WebAssembly Wrapper for Clean-Room C++17 OctiEngine
// Compiles our exact Apache-2.0 continuous-geometry octilinear push-and-shove PCB router
// directly to browser WebAssembly (`octi_engine.wasm` + `octi_engine.js`) — zero server, zero KiCad!

#define OCTI_WASM_BUILD
#include "octi_engine.cpp"

#include <emscripten/bind.h>
#include <sstream>

using namespace emscripten;

class WasmOctiRouter {
public:
    std::unique_ptr<OctiEngine> eng;
    int n_layers = 2;
    double def_cl = 0.20, def_w = 0.25, def_vd = 0.60, def_vdr = 0.30;

    void init(double x0, double y0, double w, double h, int layers,
              double clearance, double track_w, double via_dia, double via_drill,
              double edge_cl, double hole_cl) {
        n_layers = std::max(2, layers);
        def_cl = clearance;
        def_w = track_w;
        def_vd = via_dia;
        def_vdr = via_drill;
        eng = std::make_unique<OctiEngine>(x0, y0, w, h, n_layers, clearance, edge_cl, hole_cl);
    }

    void addEdge(double x1, double y1, double x2, double y2) {
        if (eng) eng->add_board_edge(x1, y1, x2, y2);
    }

    void addPad(double cx, double cy, double w, double h, double angle_deg,
                int shape, int layer_mask, int net_code, bool is_thru, double drill,
                double pad_cl, double ax, double ay) {
        if (eng) eng->add_pad(cx, cy, w, h, angle_deg, shape, (uint32_t)layer_mask,
                              net_code, is_thru, drill, pad_cl, ax, ay);
    }

    void deleteNet(int net_code) {
        if (eng) eng->delete_net(net_code);
    }

    // Route one 2-point connection (with A* + fine fallback + 6-deep continuous push-and-shove!)
    // Returns JSON: {"found":bool, "segs":int, "vias":int, "len":float, "blockers":[net,...]}
    std::string routeEdge(int net_code,
                          double sx, double sy, int sl,
                          double dx, double dy, int dl,
                          double width_mm, double via_dia, double via_drill, double clearance,
                          double grid_step, bool allow_shove) {
        if (!eng) return "{\"found\":false}";
        std::vector<std::tuple<double, double, int>> src, dst;
        if (sl <= 0) {
            for (int l = 1; l <= n_layers; ++l) src.emplace_back(sx, sy, l);
        } else {
            src.emplace_back(sx, sy, sl);
        }
        if (dl <= 0) {
            for (int l = 1; l <= n_layers; ++l) dst.emplace_back(dx, dy, l);
        } else {
            dst.emplace_back(dx, dy, dl);
        }

        double dist = std::hypot(dx - sx, dy - sy);
        double estep = std::max(grid_step, std::min(0.45, dist / 150.0));
        double win_m = std::max(8.0, std::min(24.0, dist * 0.65 + 6.0));

        auto r = eng->route_clean_astar(
            net_code, src, dst, width_mm, via_dia, via_drill, clearance,
            estep, 10.0f, 22000, false, win_m, 1.55f);
        if (!r.found) {
            r = eng->route_clean_astar(
                net_code, src, dst, width_mm, via_dia, via_drill, clearance,
                std::max(0.11, grid_step * 0.65), 4.5f, 30000, false, win_m, 1.75f);
        }
        if (!r.found) {
            r = eng->route_clean_astar(
                net_code, src, dst, width_mm, via_dia, via_drill, clearance,
                std::max(estep, 0.25), 4.0f, 36000, false, 0.0, 2.05f);
        }
        if (!r.found && allow_shove) {
            r = eng->route_clean_shove(
                net_code, src, dst, width_mm, via_dia, via_drill, clearance,
                std::max(0.12, grid_step * 0.7), 5.5f, 24000, win_m);
        }
        std::vector<int> blks;
        if (!r.found) {
            auto sr = eng->route_clean_astar(
                net_code, src, dst, width_mm, via_dia, via_drill, clearance,
                std::max(0.16, estep), 6.0f, 18000, true, win_m, 1.6f);
            for (auto& kv : sr.blockers) {
                if (kv.first > 0 && kv.first != net_code) blks.push_back(kv.first);
            }
        }
        std::ostringstream os;
        os << "{\"found\":" << (r.found ? "true" : "false")
           << ",\"segs\":" << r.segs_added
           << ",\"vias\":" << r.vias_added
           << ",\"len\":" << r.length_mm
           << ",\"blockers\":[";
        for (size_t i = 0; i < blks.size(); ++i) {
            if (i) os << ",";
            os << blks[i];
        }
        os << "]}";
        return os.str();
    }

    std::string polish() {
        if (!eng) return "{\"pruned\":0,\"mitered\":0}";
        int p = eng->prune_dangling_stubs(6);
        int m = eng->miter_and_merge_corners(4);
        p += eng->prune_dangling_stubs(4);
        std::ostringstream os;
        os << "{\"pruned\":" << p << ",\"mitered\":" << m << "}";
        return os.str();
    }

    // Export all active copper segments & vias as compact JSON arrays for 60-FPS HTML5 Canvas rendering!
    std::string getCopperJson() const {
        if (!eng) return "{\"segs\":[],\"vias\":[]}";
        std::ostringstream os;
        os.precision(4);
        os << std::fixed;
        os << "{\"segs\":[";
        bool first = true;
        for (const auto& s : eng->segs) {
            if (!s.active) continue;
            if (!first) os << ",";
            first = false;
            os << "[" << s.net_code << "," << s.x1 << "," << s.y1 << ","
               << s.x2 << "," << s.y2 << "," << (2.0 * s.half_w) << "," << s.layer << "]";
        }
        os << "],\"vias\":[";
        first = true;
        for (const auto& v : eng->vias) {
            if (!v.active) continue;
            if (!first) os << ",";
            first = false;
            os << "[" << v.net_code << "," << v.x << "," << v.y << ","
               << (2.0 * v.radius) << "," << (2.0 * v.drill_r) << "," << v.l_lo << "," << v.l_hi << "]";
        }
        os << "]}";
        return os.str();
    }
};

EMSCRIPTEN_BINDINGS(octi_wasm_module) {
    class_<WasmOctiRouter>("WasmOctiRouter")
        .constructor<>()
        .function("init", &WasmOctiRouter::init)
        .function("addEdge", &WasmOctiRouter::addEdge)
        .function("addPad", &WasmOctiRouter::addPad)
        .function("deleteNet", &WasmOctiRouter::deleteNet)
        .function("routeEdge", &WasmOctiRouter::routeEdge)
        .function("polish", &WasmOctiRouter::polish)
        .function("getCopperJson", &WasmOctiRouter::getCopperJson);
}
