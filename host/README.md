# Host software

Python for the computers around the test rig. Design: [docs/design/orchestration.md](../docs/design/orchestration.md).

| Folder | Content |
| --- | --- |
| `rigkit/` | Package with no experiment-specific code: configuration, wiring drawings, control-bus protocol and nodes, run files, storage and time calculations, calibration, camera checks, coordinate frames and placement, run-condition log, burst load, Windows diagnostics, sessions, live collector, dashboard page and replay |
| `rigkit/library/` | Board pin maps and part definitions as JSON |
| `laptop/orchestration.ipynb` | The notebook for the orchestration laptop |
| `laptop/configs/` | Experiment configurations; `bench_example.json` is the example wiring from `docs/bringup/` |
| `pi/` | Raspberry Pi service: bus master, time marks, TCP door for the laptop, DS18B20 and GPS logging |
| `testpc/` | Test PC agent: burst load, external workloads, Windows diagnostics |
| `tests/` | Tests for `rigkit`, and for the Teensy firmware's node code built for the PC |

## Use on the orchestration laptop (WinPython 3.12, Windows 10 or 11)

1. While the laptop still has internet, open the WinPython Command Prompt and run `pip install -r host\requirements.txt`. WinPython already carries most of these.
2. Start Jupyter Notebook from WinPython and open `host/laptop/orchestration.ipynb`.
3. Run the cells from the top. With `SIMULATE = True` everything runs without hardware against simulated nodes.

Section 12 of the notebook starts the live dashboard, a page served from the laptop at `http://127.0.0.1:8050/` (add `?view=show` for the layout without menus); section 13 replays a recorded session on the same page. Neither needs internet or packages beyond the list above.

After a run, section 13 also opens the recorded files directly (`rigkit.dataset`), shows spectra and spectrograms with controls and notches (`rigkit.explore`), and writes copies for others as CSV for spreadsheets or MATLAB files (`rigkit.export`).

Section 13 goes on to get the data off the loggers with a SHA-256 and block check of every copy (`rigkit.offload`), judge whether the recording is usable (`rigkit.quality`), write one self-contained report page per session (`rigkit.report`), and analyse it: errors against vibration level, transmissibility, the vibration environment for a test laboratory, slow motion, clock agreement (`rigkit.analysis`, `environment`, `motion`, `synccheck`). In practice mode these work on a made-up session with known content (`rigkit.practice`).

Without a shaker, section 8.5 checks sensors and cameras against an arm swung by a servo (`rigkit.swingarm`, which needs the package `servoshaker` from [open-servo-shaker](https://github.com/ticohannan/open-servo-shaker), where the arm and its firmware live); section 9.1 switches the lights for the tags and the loggers' sync LEDs, which tie the cameras' clocks to the loggers'.

Board and system drawings, link checks and ngspice decks from a configuration: `python -m rigkit.wiring config.json out_folder [--proposals folder]` (`rigkit.wiring`, which needs the package `wiremodel` from [open-wiring-model](https://github.com/ticohannan/open-wiring-model); guide in `docs/bringup/wiring-model.md`).

What a session folder holds after that, beside the configuration and the log: `cards/<logger>/` (run files), `offload.json`, `live.jsonl`, `quality.json`, `quality.html`, `report.html`, `catalogue.json`, and in practice mode `faults.jsonl`.

The notebook finds `rigkit` by its folder, so nothing needs installing. To use `rigkit` from another project, run `pip install -e host` or copy the `rigkit` folder.

## Tests

```
python -m pytest host/tests -q
```

The firmware tests build `firmware/teensy/rig_node/host_test/emulator.cpp` with `g++` and are skipped where it is missing.

Prepared with assistance from AI.
