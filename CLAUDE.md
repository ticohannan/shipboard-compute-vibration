# Working in shipboard-compute-vibration

- Code: Teensy 4.1 Arduino sketches in `firmware/teensy/<sketch>/`. Build check: `arduino-cli compile --fqbn teensy:avr:teensy41 firmware/teensy/<sketch>` (Teensy core from https://www.pjrc.com/teensy/package_teensy_index.json; tested with teensy:avr 1.62.0). Arduino libraries beyond the Teensy core are pinned in `firmware/teensy/libraries.txt` (`Name@version`, as `arduino-cli lib search` shows it), which CI installs before compiling; add one there in the same commit as the sketch that needs it. No hardware tests run automatically. Add new commands and layout here when they exist; don't write placeholders.
- Host Python in `host/`: package `rigkit` (nothing experiment-specific goes in it: boards and parts are JSON in `host/rigkit/library/`, experiments are JSON in `host/laptop/configs/`), the laptop notebook `host/laptop/orchestration.ipynb` (committed without outputs; it calls `rigkit` and holds no logic of its own), tests in `host/tests/`. Test: `python -m pytest host/tests -q`. Heartbeat checks without the notebook: `python -m rigkit.heartbeat listen|master|testpc ...` from `host/` (`docs/bringup/heartbeat-links.md`). Must run on WinPython 3.12 under Windows 10 and 11 with no internet: no new dependency without adding it to `host/requirements.txt`. The live page `host/rigkit/web/dashboard.html` is one file with no outside resources (no CDN scripts, fonts or images); the live collector (`host/rigkit/live.py`) only reads from the rig. Design, control-bus message table and file formats: `docs/design/orchestration.md`. The Python node (`host/rigkit/node.py`) and the firmware node (`firmware/teensy/rig_node/rk_node.cpp`) must answer alike; `host/tests/test_firmware.py` builds the firmware's node code with `g++` and runs the bus tests against it.
- `firmware/teensy/rig_node/`: `rk_core.h`, `rk_node.*` and `rk_parts.h` make no Arduino or Teensy calls (they also compile on a PC); board code goes in `rig_board.cpp`, and `rig_node.ino` holds only the description (Arduino rewrites `.ino` files, which broke functions taking types defined later). Names there carry prefixes (`M_`, `ST_`, `R_`, `StreamInfo`) because the Teensy core defines `Stream`, `FILE_READ` and similar. `host_test/` is not compiled by Arduino.
- `host/pi/` and `host/testpc/` hold entry points and setup notes only; their logic is in `rigkit`.
- `docs/bringup/`: bench procedures, generic wiring and test plans. New results do not go here (see "What goes in this repository").
- `datasheets/<part>/`: unmodified third-party files plus `MANIFEST.md` (publisher, source URL, retrieval date, bytes, SHA-256); outside the BSD license. Files over 25 MB are listed under "Release assets" in the manifest, not committed.
- `docs/hardware/<part>.md`: our own spec notes; every number labelled with its source and date.
- Hooks: enable once per clone with `git config core.hooksPath tools/hooks`. They refuse files over 25 MB, AI attribution lines in commit messages, and any term listed in `.git/info/blocked-terms` (one per line, kept out of the repository). CI runs the same checks with `tools/ci/policy_check.sh`.
- Large files (vibration recordings, logs, solver output) never go in git; bulk files are release assets that Tico uploads from his computer with `gh`, listed with name, size, SHA-256 and origin in a committed note.
- Label every number documented (source and date), assumed, simulated or measured.

## What goes in this repository
This repository is public: a pushed branch or an open pull request is visible to everyone at once and cannot be fully removed.
- In: reusable code, generic procedures, manufacturers' datasheets for ordinary parts, example configurations with assumed values.
- Out: anything that describes the actual setup or was measured on it. That covers the test PC and other hardware under test (models, specifications, settings, photos), sensor and camera positions, wiring as built, test results, bench notes, calibration values, logs, real configuration files, trial dates and places. These go to the project's private repository.
- If unsure, treat it as private. Do not redact a document to make it public: if any part is private, the whole document is.
- The same holds for commit messages, branch names, pull request text, issues and comments. "Tested on bench hardware" is fine; results are not.
- Before a push by anyone other than Tico, show the person the repository name, that it is public, each file with one line on its content, the commit message and the pull request text, and wait for a yes. If the private repository cannot be reached, stop; do not push here instead.

## Commits, branches and pull requests
- Authors: Tico Hannan and McKay Roach. Every commit keeps the author who did the work: squash-merging a pull request keeps its author, and work committed on someone's behalf uses `git commit --author="Name <noreply address>"`.
- Commit under your own name and GitHub noreply address; check `git config user.name` and `user.email` before the first commit in a clone. Tico commits as Tico Hannan <327236309+ticohannan@users.noreply.github.com>.
- No Co-Authored-By, Claude-Session or "Generated with" lines in commits, pull requests, files, reports or comments.
- Sponsor and partner organisations are not named anywhere in this repository: files, commit messages, branch names, pull requests or issues.
- Working for Tico (`ticohannan`): when he asks for a push, commit straight to main and push main, with no branch and no pull request unless he asks.
- Everyone else: work on a branch named `<github-username>/<topic>`, push it and open a pull request to main. The `checks`, `host` and `firmware` CI jobs must pass; Tico merges.
- If a push is rejected, pull with rebase, rerun the checks and push again. Never force-push main or rewrite its history.
- AI-use statement: allowed, exactly "Prepared with assistance from AI." (README and documents) and no vendor or model name.
- Published text has no AI-workflow or chat-session talk and no responsibility boilerplate; refer to Tico as "Tico". Copyright "Tico Hannan", BSD-3-Clause.
