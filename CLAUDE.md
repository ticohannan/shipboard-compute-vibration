# Working in shipboard-compute-vibration

- Code: Teensy 4.1 Arduino sketches in `firmware/teensy/<sketch>/`. Build check: `arduino-cli compile --fqbn teensy:avr:teensy41 firmware/teensy/<sketch>` (Teensy core from https://www.pjrc.com/teensy/package_teensy_index.json; tested with teensy:avr 1.62.0). No hardware tests run automatically. Add new commands and layout here when they exist; don't write placeholders.
- `docs/bringup/`: bench procedures, wiring and test plans.
- `datasheets/<part>/`: unmodified third-party files plus `MANIFEST.md` (publisher, source URL, retrieval date, bytes, SHA-256); outside the BSD license. Files over 25 MB are listed under "Release assets" in the manifest, not committed.
- `docs/hardware/<part>.md`: our own spec notes; every number labelled with its source and date.
- Large files (vibration recordings, logs, solver output) never go in git: enable the hook once per clone with `git config core.hooksPath tools/hooks` (refuses files over 25 MB); bulk files are release assets that Tico uploads from his computer with `gh`, listed with name, size, SHA-256 and origin in a committed note.
- Label every number documented (source and date), assumed, simulated or measured.

## Authorship and pushing
- Commit as Tico Hannan <327236309+ticohannan@users.noreply.github.com>. Tico is the author: no Co-Authored-By, Claude-Session or "Generated with" lines in commits, files, reports or comments.
- When Tico asks for a push, commit straight to main and push main: no branch and no pull request unless he asks. If the push is rejected, pull with rebase, rerun the checks and push again. Never force-push or rewrite history.
- AI-use statement: allowed, exactly "Prepared with assistance from AI." (README and documents) and no vendor or model name.
- Published text has no AI-workflow or chat-session talk and no responsibility boilerplate; refer to Tico as "Tico". Copyright "Tico Hannan", BSD-3-Clause.
