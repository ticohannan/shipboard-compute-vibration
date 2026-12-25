# Wiring model: board and system drawings, link checks and ngspice decks

A configuration already says which pin goes where. With a few more entries it also says how long each cable is and what it is made of, and from that `rigkit.wiring` makes

- a drawing of the whole rig: boards and the links between them;
- a drawing of each board: the controller's pins and every part wired to them;
- a drawing of each modelled link, with every electrical quantity and its label;
- checks on each link, with the unknown quantities allowed to move over their ranges, and a list of which unknowns to measure first;
- ngspice decks for the same circuits and, when ngspice is installed, plots of the voltages they give.

The models are in a separate package, `wiremodel` ([open-wiring-model](https://github.com/ticohannan/open-wiring-model)); its own documents describe the formulas, the decks and how to describe a module that has no schematic. This page covers its use with a rig configuration.

```
cd host
python -m rigkit.wiring laptop/configs/bench_example.json wiring_out
```

`wiring_out/report.md` is the place to start. The notebook's section 3.7 does the same for the working configuration and shows the drawings and verdicts in place. Exit code 1 means a problem in the configuration or a failing check; `--strict` also counts a check that depends on an unknown, and `--report-only` counts only problems, conflicts and stale proposals (for an automatic run that should not go red over a known finding).

## Installing

`wiremodel` is the optional line at the end of `host/requirements.txt`; everything else in `rigkit` runs without it.

ngspice is optional as well. Without it the report carries the calculated results and the decks are written but not run. To have them run:

- Linux and the Pi: `sudo apt-get install ngspice`.
- Windows: download the 64-bit package from https://ngspice.sourceforge.io, unzip it (for example to `C:\Spice64`) and set the environment variable `NGSPICE` to `C:\Spice64\bin\ngspice_con.exe`. Do this while the laptop is online; it needs no internet afterwards.

## The `wiring` section

All of it is optional. A link without lengths is not modelled, and the report says so.

```json
"wiring": {
  "boards": {"teensy_b": {"construction": "protoboard with jumpers"}},
  "links": {
    "rs485": {
      "cable": "cat5e_pair",
      "segments_m": [ {"typ": 0.3, "min": 0.1, "max": 0.5, "unit": "m", "label": "assumed"}, ... ],
      "stubs_m": {"teensy_a": {...}},
      "bias_ohm": {"pi": {...}},
      "modules": {"pi": "xy485"},
      "unpowered": ["laptop"]
    }
  },
  "pulses": {
    "gps": {"module": "gps_pps", "series_ohm": {...},
            "runs": {"pi": {"cable": "jumper_pair", "length_m": {...}},
                     "pps_b": {"cable": "cat5e_pair", "length_m": {...}, "series_ohm": {...}}}}
  },
  "feeds": {
    "teensy_b": {"from": "pi", "supply_module": "supply_5v", "cable": "cat5e_pair", "pairs": 2,
                 "length_m": {...}, "fuse_ohm": {...}}
  },
  "modules": {}, "cables": {}
}
```

| Entry | Meaning |
| --- | --- |
| `links.<link>.segments_m` | Cable length between neighbouring stations, in the order of the link's `stations` (which is the order along the cable): one entry fewer than stations |
| `links.<link>.stubs_m` | Per node: length from the main cable to its transceiver |
| `links.<link>.bias_ohm` | Per node: added bias, the sum of the resistor from A to the supply and the one from B to ground |
| `links.<link>.modules` | Per node: which module description stands for its transceiver. Without it, a `transceiver` text containing "XY-485" gives `xy485`, anything else `rs485_generic` |
| `links.<link>.unpowered` | Nodes that stay connected but switched off |
| `pulses.<device>` | The device whose pulse is distributed (a GPS). `runs` has one entry per input: the node's own id for the pin on the device's own node, and the id of each `pps_input` device. A series resistor listed in a `pps_input` device's `components` is used when the run names none; `series_ohm` beside `runs` is a resistor at the output before the runs split |
| `feeds.<node>` | A node fed over a cable. Typical and peak current come from the `power` section's load of the same name unless given here as `i_typ` and `i_peak` |
| `modules`, `cables` | Descriptions that add to the package's library or replace entries |

Every value is a quantity: `typ` and optionally `min` and `max`, a `unit`, and a `label` out of `documented`, `measured`, `calculated`, `assumed`. A bare number is refused. An unknown is an assumed quantity with a wide range.

## Reading the report

Each check has a verdict:

| Verdict | Meaning | What to do |
| --- | --- | --- |
| ok | Passes wherever the unknowns land | Nothing |
| depends | Passes at the typical values, fails somewhere in the ranges | Measure the quantities listed under "measure first", enter them as `measured`, build again |
| fails | Fails at the typical values | Change the wiring (as a proposal), or show by measurement that an assumed value is wrong |

A calculated figure and a simulated one that disagree by much mean that one of the two models is wrong: report it against `open-wiring-model`.

How to measure each kind of unknown with a multimeter, an LCR meter and an oscilloscope is in that project's `docs/black-box-modules.md`.

## Proposing a change

The configuration describes the rig as wired. A planned change is a small file in a `proposals` folder beside it that changes only what it names:

```json
{
  "proposal": "wiremodel.proposal/1",
  "id": "termination-off",
  "title": "Run the short line without termination",
  "by": "name", "date": "2026-01-01",
  "status": "open",
  "reason": "The idle level falls under 200 mV with both terminations on.",
  "expects": {"links.rs485.stations.0.node": "pi"},
  "changes": {"links": {"rs485": {"terminated": false, "stations": [ ... ]}}}
}
```

```
python -m rigkit.wiring config.json wiring_out --proposals proposals
```

applies every open and built proposal, writes `changes.md` (each proposal with its reason and its changes in plain lines) and `config-merged.json`, checks the merged configuration, and builds drawings, checks and decks from it. Two proposals that set the same value differently are reported as a conflict; a proposal whose `expects` no longer holds is reported as stale. Either gives exit code 1.

The cycle: propose, check, wire it, set `status` to `built`, then fold the changes into the configuration and delete the proposal in one commit. Measured values are not proposals: they go straight into the configuration with the label `measured`, the instrument and the date.

## What the drawings are not

They are block drawings with every value written on them, made for checking and for finding a wire, not symbol schematics for manufacture. The link models leave things out (listed per model in the package's `docs/links-and-decks.md`); a passing check is a reason to expect the bench test to pass, not a replacement for it.

Prepared with assistance from AI.
