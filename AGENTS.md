# Repository guidance

## Desktop test builds

After an interactively testable change, build the Card Desk desktop app from the updated checkout and give the user a clickable link to the runnable desktop artifact. Use the desktop build for hands-on testing because importing requires the desktop app. Reserve standalone Edge previews for automated browser checks.

## Renderer migration

Treat switching the default renderer or retiring Classic as a separate migration decision.

## UI review

When creating or changing a user-facing interface, apply the shared UI review skill before delivery. For new UI rules, rule adjustments or banned phrases, update its canonical ruleset. Read and edit `~/.agents/skills/ui-review/SKILL.md` for those rules.

## Headless browser checks on Windows

On Windows, `python run_card_desk.py --check` and the smoke test in `--build` already run inside the wrapper. Packaging and interactive launches have no test deadline.

For other automated desktop WebView2 checks, including one-off scripts in `build/`, run the full driver through `python -m prototypes.run_browser_check -- python -m <driver_module>`. Use `prototypes.webview_check.run_check(window, check)` for single-window probes so the window closes on success or failure. The outer wrapper also cleans up hung checks and their helpers at the deadline. Launch the regular desktop app for interactive handoff.

Run the entire visual-test driver through `python -m prototypes.run_browser_check -- node <driver.js>`, including for one-off probes. For direct Edge commands, pass the Edge executable and its arguments in place of Node and the script. Give Edge a fresh temporary browser profile and pass `--edge-skip-compat-layer-relaunch` so the driver can track the browser it started. The wrapper contains descendant processes in a Windows Job Object and enforces a 120-second default deadline. Use `--timeout SECONDS` before `--` for a check that needs a different deadline.
