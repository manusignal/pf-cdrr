# PF-CDRR + OctiEngine KiCad 8/9 Action Plugin

One-click PCB autorouting directly inside KiCad PCB Editor using our Apache-2.0 zero-KiCad C++17 continuous octilinear push-and-shove kernel (`octi_engine`) and PathFinder + reversible CD-RR solver.

## Installation (30 Seconds)

1. Copy this folder (`kicad_pfcdrr_plugin`) into your KiCad scripting plugins folder:
   - **macOS:** `~/Documents/KiCad/9.0/scripting/plugins/kicad_pfcdrr_plugin/`
   - **Linux:** `~/.local/share/kicad/9.0/scripting/plugins/kicad_pfcdrr_plugin/`
   - **Windows:** `%USERPROFILE%\Documents\KiCad\9.0\scripting\plugins\kicad_pfcdrr_plugin\`
2. Set `PFCDRR_ROOT=/path/to/pf-cdrr` (or clone inside the plugin directory).
3. Inside KiCad PCB Editor, click **Tools → External Plugins → Refresh Plugins**, then click **PF-CDRR + OctiEngine Autorouter** on the top toolbar!

## Features
- **Zero-KiCad C++17 Speed:** Routes typical 2L boards in `19 ms – 1.4 s` and complex `D3-C` boards in seconds.
- **Exact Lock Preservation:** Enter any locked nets (`GND, +3V3, CLK`) — their existing copper is untouched (`0 nm` drift).
- **HDI Blind Microvia Support:** Optional adjacent-layer blind/buried microvias for 4L–8L BGA designs.
- **100% Air-Gapped Local Execution:** Zero cloud uploads, zero telemetry.
