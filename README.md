# shipboard-compute-vibration

Test code for measuring vessel motion and machinery vibration at a desktop PC with a full-size GPU. The test PC case rides on a vessel. Two logger nodes record:

1. Wave-induced vessel motion: roll, pitch, heave and slamming.
2. Machinery vibration from engines, generators, propeller and pumps, as it reaches the PC case, the motherboard and the GPU.

## Hardware

| Role | Part | Interface |
| --- | --- | --- |
| Logger, one per node | Teensy 4.1 (pre-soldered headers), built-in microSD socket | |
| Vibration and shock (class B) | ST IIS3DWB on the STEVAL-MKI208V1K kit | SPI |
| Wave motion and tilt (class A) | ST LSM6DSV16X, SparkFun Micro 6DoF breakout (SEN-21336) | I2C only (Qwiic) |
| Impacts above the class B range | Analog Devices ADXL375, Adafruit breakout | I2C or SPI |
| Time base | Adafruit Ultimate GPS (PPS output) with an active external antenna | UART + PPS |
| Control bus | Waveshare isolated TTL-to-RS485 modules | UART |
| Bus master | Raspberry Pi 5 with a Waveshare isolated RS485 HAT | RS485 |
| Laptop link (Windows, Python) | Waveshare USB-to-UART adapter with a TTL-to-RS485 module | RS485 |

Node 1 sits at the PC case, with vibration sensors at the case base, on the motherboard near the PCIe slot, and at the free end of the GPU card. Node 2 is a deck reference near the engine room.

Each node logs its own sensors to local microSD. RS485 carries start, stop and status only. The Pi schedules each start and stop on a GPS PPS edge so that both nodes begin and end together.

## Layout

- `datasheets/`: unmodified manufacturer datasheets, drawings and pinout cards, one subfolder per part, each with a `MANIFEST.md` (third-party files, see License)
- `docs/hardware/`: specification notes for each part as used in this project
- `docs/bringup/`: breadboard bring-up and bench test procedures
- `firmware/teensy/`: Teensy 4.1 sketches, one folder per sketch: the bring-up sketches and `rig_node/`, the logger firmware for the control bus
- `docs/design/`: design of the orchestration, firmware and test software; common faults and the checks for them
- `host/rigkit/`: Python package for configuration, wiring drawings, the control bus, checks and calibration; not tied to this experiment
- `host/laptop/`: the Jupyter notebook for the orchestration laptop and the experiment configuration files
- `host/pi/`: Raspberry Pi service (RS485 master, time marks, status log, DS18B20 and GPS logging)
- `host/testpc/`: agent for the test PC (loads and Windows diagnostics)
- `host/tests/`: tests for `rigkit` and for the firmware's node code

Folders added as their code arrives:

- `analysis/`: reading the binary log files, spectra and Grms

## Setup

Enable the repository's pre-commit hook once per clone:

```
git config core.hooksPath tools/hooks
```

## Contributing

Changes to `main` come through pull requests from branches named `<github-username>/<topic>`. CI builds every Teensy sketch, runs the Python unit tests in `host/tests/` and runs the repository checks in `tools/ci/policy_check.sh` on each pull request and each push to `main`.

This repository holds reusable code, generic procedures and example configurations. Test results, wiring as built, sensor positions and details of the hardware under test are kept elsewhere and do not belong in files, commit messages or pull requests here.

## Large files

Recordings, logs and analysis output do not go in git. The pre-commit hook refuses any staged file over 25 MB. Bulk files are attached to GitHub releases, and each one is listed in a committed note with its name, size, SHA-256 and origin.

## Numbers

Every number in this repository is labelled as documented (with source and date), assumed, simulated or measured.

## Authors

Tico Hannan and McKay Roach. The commit history shows who contributed each part.

## License

BSD 3-Clause. Copyright (c) 2026, Tico Hannan. See [LICENSE](LICENSE).

The files in `datasheets/` belong to their publishers and are not covered by this license; see [datasheets/README.md](datasheets/README.md).

Prepared with assistance from AI.
