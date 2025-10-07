# Quick Wedge Flipbook

Wedge any numeric parameter of a simulation and compare the results in MPlay — each MPlay frame is one wedge value. No TOPs needed.

## Install

Double-click `install.bat`.

It writes `packages/quick_wedge.json` into every `Documents/houdiniXX.X` folder. That file points Houdini at **this folder**, so Houdini loads the tool directly from here: edit, `git pull` or move nothing — changes are live (the Python module reloads on every use; a change to `PARMmenu.xml` needs a Houdini restart).

If you move this folder, run `install.bat` again. To remove: `install.bat -Uninstall`.

## Use

1. Go to the frame you want to judge.
2. Right-click a float, int, toggle or menu parameter → **Quick Wedge Flipbook...**
   - Right-click the parameter **label** to wedge all components (e.g. `1 0 0` → `3 0 0`).
   - Right-click a **single field** to wedge only that component.
3. Depending on the parameter type:
   - **Float / int:** enter Min, Max, Steps, and optionally a resolution (`1280 720`).
   - **Menu / toggle:** check the entries to wedge in a list (all are pre-checked), then optionally a resolution.

For every value it sets the parameter, resets all DOP networks, re-simulates up to the current frame and flipbooks that frame from the current viewport. Then MPlay opens the sequence.

- Output: `$HOUDINI_TEMP_DIR/quick_wedge/<hip>_<node>_<parm>/wedge.####.jpg` + `legend.txt` (frame → value). `$HOUDINI_TEMP_DIR` defaults to `%TEMP%/houdini_temp`. Each run replaces its folder; folders older than 7 days (`KEEP_DAYS` in the script) are deleted on the next run.
- The original value (including keyframes/expressions) and the current frame are restored afterwards.
- Each image has a small semi-transparent label at the bottom-right: wedge number, node, parameter and value (drawn with Houdini's bundled OpenImageIO).
- Cancel from the progress bar, or interrupt the flipbook (Esc), to stop and keep the wedges finished so far.

## Limitations

- Resets every DOP network in the scene. File Cache nodes are not touched, so a cached sim won't change.
- Every wedge re-simulates from the start frame, so later frames are slower.

## Files

| File | Purpose |
|---|---|
| `PARMmenu.xml` | Adds the parameter right-click menu item |
| `scripts/python/quick_wedge.py` | The tool |
| `install.bat` / `install.ps1` | Registers this folder as a Houdini package |
| `.gitignore` | Keeps Python's `__pycache__` out of git |
