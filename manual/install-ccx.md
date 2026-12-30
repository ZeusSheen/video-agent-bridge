# Installing the panel as a .ccx

Part of the ppro-bridge manual. Start at `SKILL.md` in the repository root (preconditions, the command
table, failures and guards); this file holds the detail for the commands it names.

## Installing the panel as a .ccx (not yet tested on this machine)

The usual route is UXP Developer Tool (`start_bridge.bat`). A .ccx installs the panel
through Creative Cloud instead, so Premiere loads it without UDT or developer mode:
- `python scripts/build_ccx.py` (repository root) writes `dist/video-agent-bridge-<version>.ccx`:
  the manifest's `host` as one object, `lib/build.js` saying `dev: false, packaged: true`
  (no `api_smoke`; `--dev` keeps dev), and `launcher.json` naming this checkout's
  `start_bridge.bat` for the panel's Start bridge button. It refuses a manifest whose
  network rule is not exactly `["ws://localhost/"]` or whose launchProcess cannot run a
  `.bat`, checks the zip (no data descriptors, every module present), prints the UPIA
  install command and runs nothing.
- That package is for this machine: `launcher.json` names its folder. For other people:
  `python scripts/build_ccx.py --public` writes `dist/video-agent-bridge-panel-<version>.ccx`,
  which starts no program (Adobe's Marketplace lets a plugin with a companion app open web
  pages only), names no folder of this machine, leaves out the test handlers and has icons
  for dark and light themes (`python scripts/make_icon.py --ccx [--listing DIR]` draws them,
  and the listing's 48 / 96 / 192 px images). Its button says **Get the bridge** and opens the
  latest GitHub release; the bridge itself is started from the Start menu or at login. With
  `--id <id>`: the id Adobe's Developer Distribution portal issued for the listing
  (`…-panel-store-<version>.ccx`; put the same id in `ppro_bridge/ccx.py` `STORE_ID`). The
  GitHub package keeps the other id: Adobe asks for two different ones.
- Installing is the user's call: ask first. With Premiere closed:
  `UnifiedPluginInstallerAgent.exe /install "<the .ccx>"` (Creative Cloud's installer, under
  `Common Files\Adobe\Adobe Desktop Common\RemoteComponents\UPI\`). Upgrade = `/remove
  "Video Agent Bridge"`, then `/install`, also with Premiere closed: installing over a version
  does not reload it (a .ccx from 0.8.1 or older is listed as "Agent Bridge": remove it under that name). UPIA blocks ~3 minutes while Premiere starts (-642), and rapid calls
  can wedge it until Creative Cloud restarts: one call at a time.
- Same plugin id as the UDT panel: unload that one in UDT before installing. To try a
  .ccx next to it, `--id <other id> --name "<other name>"` builds a test package UXP keeps
  apart (the broker still takes one live panel at a time).
- A Premiere update can unregister a .ccx plugin (its folder stays, Premiere no longer
  shows it). `python -m ppro_bridge.doctor` asks UPIA (`/list all`, read-only, once) and
  prints the repair `/install` command. UPIA listed no Premiere Beta on this machine
  (12 Dec 2026: Premiere Pro 27.0.1 only, with the Beta 27.2 installed): the Beta keeps UDT.
- ping: a panel installed from this checkout's .ccx is not `stale` (if UPIA installs the
  files unchanged, which is not measured yet); a packaged panel (`build.packaged`) with
  other code is told to rebuild and reinstall, not to Reload.
