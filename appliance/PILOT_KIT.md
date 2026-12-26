# Supervised local KiCad pilot

Use only approved copies of two- or four-layer projects with straight tracks and through vias. Confirm the project rules, net names and expected changes with the designer. Designs with arcs, blind vias or board-specific rules outside the evaluator need separate review.

Build both native modules and the PCBWorld KiCad bindings as described in [the experiment setup](../experiments/README.md). The base container alone supports the clean preview. PNS requires a compatible KiCad runtime.

## Rehearse the repair

In a new working directory copy the original board and project as input.kicad_pcb and input.kicad_pro. Preserve the complete original project separately. Use the following command from the repository root with the paths adjusted to your working directory. Replace /DATA with an exact net on the board.

```sh
python3 specctra_eco.py --engine pns --board input.kicad_pcb --project input.kicad_pro \
  --lock-existing --eco-rip-net /DATA --no-highspeed --time-budget 60 \
  --out-pcb candidate.kicad_pcb --out-ses candidate.ses --verify-roundtrip > audit.json
```

Check the exit code. A failed run leaves previous outputs untouched, so only review files from a successful run. The JSON lists protected nets and the nets changed since the selected copper was removed. Lock-existing protects nets with existing routes. Previously unrouted nets may receive new copper. Review the changed list for unintended additions.

The native comparison checks straight-track layer, endpoints and width plus through-via position, diameter, drill and layer span. The session comparison rounds to a 100 nm grid. Neither check covers zones, footprint placement or every padstack property. Review the exported board with its project and custom rules in KiCad, run native DRC, and compare protected areas visually. Retain the old project until the engineer approves a separate revision.

## Local preview

Run `python3 appliance/server.py --host 127.0.0.1 --port 8090` and open [the local UI](http://127.0.0.1:8090). Use the bundled sample for an unverified clean preview. The optional instruction preview proposes a selection. Review and enter explicit constraints separately for PNS. The service stores job files under the system temporary directory in `pfcdrr_appliance_jobs`. Use an isolated local machine and agree on retention before using private inputs.

For each attempt record setup, solver, review and cleanup time, the previous manual time, acceptance, any unwanted changes and reasons for rejection. Stop the pilot if protected copper changes.
