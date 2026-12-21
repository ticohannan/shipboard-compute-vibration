# Working in shipboard-compute-vibration

- Code: Teensy 4.1 Arduino sketches in `firmware/teensy/<sketch>/`. Build check: `arduino-cli compile --fqbn teensy:avr:teensy41 firmware/teensy/<sketch>` (Teensy core from https://www.pjrc.com/teensy/package_teensy_index.json; tested with teensy:avr 1.62.0). Arduino libraries beyond the Teensy core are pinned in `firmware/teensy/libraries.txt` (`Name@version`, as `arduino-cli lib search` shows it), which CI installs before compiling; add one there in the same commit as the sketch that needs it. No hardware tests run automatically. Add new commands and layout here when they exist; don't write placeholders.
- `docs/bringup/`: bench procedures, wiring and test plans.
- `datasheets/<part>/`: unmodified third-party files plus `MANIFEST.md` (publisher, source URL, retrieval date, bytes, SHA-256); outside the BSD license. Files over 25 MB are listed under "Release assets" in the manifest, not committed.
- `docs/hardware/<part>.md`: our own spec notes; every number labelled with its source and date.
- Hooks: enable once per clone with `git config core.hooksPath tools/hooks`. They refuse files over 25 MB, AI attribution lines in commit messages, and any term listed in `.git/info/blocked-terms` (one per line, kept out of the repository). CI runs the same checks with `tools/ci/policy_check.sh`.
- Large files (vibration recordings, logs, solver output) never go in git; bulk files are release assets that Tico uploads from his computer with `gh`, listed with name, size, SHA-256 and origin in a committed note.
- Label every number documented (source and date), assumed, simulated or measured.

## Commits, branches and pull requests
- Commit under your own name and GitHub noreply address; check `git config user.name` and `user.email` before the first commit in a clone. Tico commits as Tico Hannan <327236309+ticohannan@users.noreply.github.com>.
- No Co-Authored-By, Claude-Session or "Generated with" lines in commits, pull requests, files, reports or comments.
- Sponsor and partner organisations are not named anywhere in this repository: files, commit messages, branch names, pull requests or issues.
- Working for Tico (`ticohannan`): when he asks for a push, commit straight to main and push main, with no branch and no pull request unless he asks.
- Everyone else: work on a branch named `<github-username>/<topic>`, push it and open a pull request to main. The `checks` and `firmware` CI jobs must pass; Tico merges.
- If a push is rejected, pull with rebase, rerun the checks and push again. Never force-push main or rewrite its history.
- AI-use statement: allowed, exactly "Prepared with assistance from AI." (README and documents) and no vendor or model name.
- Published text has no AI-workflow or chat-session talk and no responsibility boilerplate; refer to Tico as "Tico". Copyright "Tico Hannan", BSD-3-Clause.
