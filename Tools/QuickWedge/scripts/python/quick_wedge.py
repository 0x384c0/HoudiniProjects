"""
Quick Wedge Flipbook
--------------------
Right-click any numeric parameter -> "Quick Wedge Flipbook..."
Enter min / max / steps. For every wedge value it:
  1. sets the parameter
  2. resets all DOP / simulation networks
  3. cooks the sim up to the current frame and flipbooks that single frame
The images are written to  $HOUDINI_TEMP_DIR/quick_wedge/<hip>_<node>_<parm>/wedge.0001.jpg ...
(folders older than KEEP_DAYS are deleted on the next run)
and opened in MPlay, so each "frame" in MPlay is one wedge.
The original parameter value (incl. keyframes/expressions) is restored afterwards.
"""

import os
import glob
import shutil
import subprocess
import tempfile
import time

import hou


# ----------------------------------------------------------------- helpers
def _parse_values(text, n):
    vals = [float(v) for v in text.replace(",", " ").split()]
    if len(vals) == 1 and n > 1:
        vals = vals * n
    if len(vals) != n:
        raise ValueError("Expected %d value(s), got %d: '%s'" % (n, len(vals), text))
    return vals


def _fmt(vals):
    return " ".join(("%g" % v) for v in vals)


VERBOSE = False  # True: print progress/warnings to the Houdini console
KEEP_DAYS = 7  # wedge folders older than this are deleted on the next run


def _log(msg):
    if VERBOSE:
        print("Quick Wedge: %s" % msg)


def _temp_root():
    """$HOUDINI_TEMP_DIR/quick_wedge (Houdini's temp dir, default %TEMP%/houdini_temp)."""
    base = hou.text.expandString("$HOUDINI_TEMP_DIR")
    if not base or "$" in base:
        base = os.path.join(tempfile.gettempdir(), "houdini_temp")
    return os.path.join(base, "quick_wedge")


def _cleanup_old(root):
    if not os.path.isdir(root):
        return
    cutoff = time.time() - KEEP_DAYS * 86400
    for name in os.listdir(root):
        path = os.path.join(root, name)
        try:
            if os.path.isdir(path) and os.path.getmtime(path) < cutoff:
                shutil.rmtree(path, ignore_errors=True)
        except OSError:
            pass


def _parse_res(text):
    vals = [int(v) for v in text.lower().replace(",", " ").replace("x", " ").split()]
    if vals and len(vals) != 2:
        raise ValueError("Resolution needs two numbers, e.g. 1280 720")
    return vals or None


def _ask_resolution():
    """Returns [w, h], None (= viewport) or False (= cancelled)."""
    while True:
        btn, text = hou.ui.readInput(
            "Flipbook resolution, e.g. 1280 720\nLeave blank for viewport size.",
            buttons=("Run", "Cancel"), default_choice=0, close_choice=1,
            title="Quick Wedge Flipbook")
        if btn != 0:
            return False
        try:
            return _parse_res(text)
        except Exception as e:
            hou.ui.displayMessage("Bad input: %s" % e, severity=hou.severityType.Error)


def _menu_choices(parm):
    """(values, labels) for toggle / menu parms, else None.
    values are what parm.set() expects: index for int/ordinal menus, token for string menus."""
    t = parm.parmTemplate()
    tt = t.type()
    if tt == hou.parmTemplateType.Toggle:
        return [0, 1], ["Off", "On"]
    if tt not in (hou.parmTemplateType.Menu, hou.parmTemplateType.Int, hou.parmTemplateType.String):
        return None
    try:
        tokens = list(parm.menuItems())
        labels = list(parm.menuLabels())
    except hou.OperationFailed:
        return None
    if not tokens:
        return None
    values, out_labels = [], []
    for i, (tok, lab) in enumerate(zip(tokens, labels)):
        if tok == "_separator_" or lab == "_separator_":
            continue
        values.append(tok if tt == hou.parmTemplateType.String else i)
        out_labels.append(lab or tok)
    return (values, out_labels) if values else None


def _burn_in(path, text):
    """Draw `text` in a dark box at the top-left of the image (OpenImageIO ships with Houdini)."""
    try:
        import OpenImageIO as oiio
        from OpenImageIO import ImageBufAlgo as IBA
    except ImportError:
        _log("OpenImageIO not available, no overlay")
        return
    font = os.path.join(hou.text.expandString("$HFS"), "houdini", "fonts", "DejaVuSansMono-Bold.ttf")
    src = oiio.ImageBuf(path)
    src.read(force=True)  # load fully so we can overwrite the same file
    w, h = src.spec().width, src.spec().height
    size = max(11, h // 55)
    pad = max(3, size // 3)
    roi = IBA.text_size(text, size, font)
    if not roi.defined:
        return
    # bottom-right corner
    x = w - roi.xend - pad * 2
    base = h - roi.yend - pad * 2

    # draw onto a transparent layer, then composite it over the image
    layer = oiio.ImageBuf(oiio.ImageSpec(w, h, 4, oiio.FLOAT))
    IBA.render_box(layer, x + roi.xbegin - pad, base + roi.ybegin - pad,
                   x + roi.xend + pad, base + roi.yend + pad, (0, 0, 0, 0.45), fill=True)
    IBA.render_text(layer, x, base, text, size, font, (1, 1, 1, 0.85))
    rgba = IBA.channels(src, (0, 1, 2, 1.0), newchannelnames=("R", "G", "B", "A"))
    out = IBA.channels(IBA.over(layer, rgba), (0, 1, 2))
    buf = out
    if not buf.write(path):
        _log("overlay failed: %s" % buf.geterror())


def _scene_viewer():
    viewer = hou.ui.paneTabOfType(hou.paneTabType.SceneViewer)
    if viewer is None:
        raise hou.Error("No Scene Viewer found.")
    return viewer


def _reset_all_sims():
    """Press 'Reset Simulation' on every DOP network (OBJ & SOP level)."""
    for cat in (hou.objNodeTypeCategory(), hou.sopNodeTypeCategory()):
        for type_name in ("dopnet",):
            nt = hou.nodeType(cat, type_name)
            if nt is None:
                continue
            for node in nt.instances():
                p = node.parm("resimulate")
                if p is not None:
                    p.pressButton()
    # SOP-level solvers outside dopnets (Vellum Solver SOP, Pyro Solver SOP, ...)
    # contain their own dopnet, which is caught above.


class _ParmState(object):
    """Saves & restores a parm's value, keyframes and expressions."""

    def __init__(self, parm):
        self.parm = parm
        self.keys = parm.keyframes()
        self.value = parm.eval()

    def clear(self):
        if self.keys:
            self.parm.deleteAllKeyframes()

    def restore(self):
        if self.keys:
            self.parm.deleteAllKeyframes()
            self.parm.setKeyframes(self.keys)
        else:
            self.parm.set(self.value)


# ----------------------------------------------------------------- main
def run(kwargs):
    parms = list(kwargs.get("parms") or [])
    if not parms:
        hou.ui.displayMessage("No parameter under cursor.")
        return

    frame = hou.frame()
    menu = _menu_choices(parms[0])

    if menu is not None:
        # ---------------- menu / toggle: pick entries from a list
        parms = parms[:1]
        node = parms[0].node()
        names = parms[0].name()
        values, labels = menu
        preselect = list(range(len(values)))
        chosen = hou.ui.selectFromList(
            ["%s   (%s)" % (l, v) for v, l in zip(values, labels)],
            default_choices=preselect,
            exclusive=False,
            message="Quick Wedge:  %s  [%s]\nCheck the entries to wedge. Flipbooks frame %g for each."
                    % (node.path(), names, frame),
            title="Quick Wedge Flipbook",
            column_header="Entries",
            num_visible_rows=min(max(len(values), 4), 20),
            clear_on_cancel=True,
        )
        if not chosen:
            return
        wedges = [([values[i]], labels[i]) for i in sorted(chosen)]
        res = _ask_resolution()
        if res is False:
            return
    else:
        # ---------------- numbers: min / max / steps
        # right-click on the label -> all components; on a single field -> just that one
        numeric = (hou.parmTemplateType.Float, hou.parmTemplateType.Int)
        parms = [p for p in parms if p.parmTemplate().type() in numeric]
        if not parms:
            hou.ui.displayMessage("Quick Wedge supports float, int, toggle and menu parameters.")
            return

        node = parms[0].node()
        is_int = parms[0].parmTemplate().type() == hou.parmTemplateType.Int
        cur = [p.eval() for p in parms]
        tup = parms[0].tuple()
        if len(parms) > 1 and len(parms) == len(tup) and all(p.tuple() == tup for p in parms):
            names = tup.name()  # whole vector: "wind" instead of "windx windy windz"
        else:
            names = " ".join(p.name() for p in parms)

        btn, (s_min, s_max, s_steps, s_res) = hou.ui.readMultiInput(
            "Quick Wedge:  %s  [%s]\n"
            "Enter one value per component (or one value for all).\n"
            "Flipbooks frame %g for every wedge.\n"
            "Resolution: e.g. 1280 720, leave blank for viewport size." % (node.path(), names, frame),
            ("Min", "Max", "Steps", "Resolution"),
            initial_contents=(_fmt(cur), _fmt(cur), "5", ""),
            buttons=("Run", "Cancel"),
            default_choice=0,
            close_choice=1,
            title="Quick Wedge Flipbook",
        )
        if btn != 0:
            return

        try:
            vmin = _parse_values(s_min, len(parms))
            vmax = _parse_values(s_max, len(parms))
            steps = max(1, int(s_steps))
            res = _parse_res(s_res)
        except Exception as e:
            hou.ui.displayMessage("Bad input: %s" % e, severity=hou.severityType.Error)
            return

        wedges = []
        for i in range(steps):
            t = 0.0 if steps == 1 else float(i) / (steps - 1)
            vals = [a + (b - a) * t for a, b in zip(vmin, vmax)]
            if is_int:
                vals = [int(round(v)) for v in vals]
            wedges.append((vals, _fmt(vals)))

    if not hou.simulationEnabled():
        hou.setSimulationEnabled(True)

    # ---------------- output dirs
    # images are throwaway: Houdini's temp dir, old runs deleted automatically
    root = _temp_root()
    _cleanup_old(root)
    label = "%s_%s_%s" % (hou.text.expandString("$HIPNAME"), node.name(), parms[0].tuple().name())
    out_dir = os.path.join(root, label)
    if os.path.isdir(out_dir):
        shutil.rmtree(out_dir, ignore_errors=True)
    os.makedirs(out_dir)
    tmp_dir = tempfile.mkdtemp(prefix="qwedge_")

    viewer = _scene_viewer()
    viewport = viewer.curViewport()

    states = [_ParmState(p) for p in parms]
    legend = []
    cancelled = False
    error = None

    try:
        with hou.undos.disabler():
            for s in states:
                s.clear()
            with hou.InterruptableOperation(
                "Quick Wedge", "Wedging %s" % names, open_interrupt_dialog=True
            ) as op:
                for i, (vals, desc) in enumerate(wedges):
                    idx = i + 1
                    op.updateLongProgress(float(i) / len(wedges), "Wedge %d/%d  %s = %s"
                                          % (idx, len(wedges), names, desc))

                    for p, v in zip(parms, vals):
                        p.set(v)
                    _reset_all_sims()

                    settings = viewer.flipbookSettings().stash()
                    settings.frameRange((frame, frame))
                    settings.outputToMPlay(False)
                    settings.output(os.path.join(tmp_dir, "f.$F4.jpg").replace("\\", "/"))
                    if res and len(res) == 2:
                        settings.useResolution(True)
                        settings.resolution((res[0], res[1]))
                    viewer.flipbook(viewport, settings)

                    produced = sorted(glob.glob(os.path.join(tmp_dir, "f.*.jpg")))
                    if not produced:
                        # flipbook was interrupted (Esc / its stop button): stop wedging
                        cancelled = True
                        break
                    dst = os.path.join(out_dir, "wedge.%04d.jpg" % idx)
                    shutil.move(produced[-1], dst)
                    for f in produced[:-1]:
                        os.remove(f)
                    _burn_in(dst, "%d/%d   %s  %s = %s"
                             % (idx, len(wedges), node.name(), names, desc))
                    legend.append("%4d   %s = %s" % (idx, names, desc))
    except hou.OperationInterrupted:
        cancelled = True
    except Exception as e:
        error = "%s: %s" % (type(e).__name__, e)
    finally:
        with hou.undos.disabler():
            for s in states:
                s.restore()
        _reset_all_sims()
        hou.setFrame(frame)
        shutil.rmtree(tmp_dir, ignore_errors=True)

    if not legend:
        shutil.rmtree(out_dir, ignore_errors=True)
        if error:
            hou.ui.displayMessage("Quick Wedge failed:\n%s" % error,
                                  severity=hou.severityType.Error, title="Quick Wedge")
        else:
            _log("cancelled, no wedges finished.")
        return

    legend_txt = "Quick Wedge  %s  @ frame %g\n\n%s\n" % (node.path(), frame, "\n".join(legend))
    with open(os.path.join(out_dir, "legend.txt"), "w") as f:
        f.write(legend_txt)

    # ---------------- open in MPlay (frame N == wedge N)
    mplay = os.path.join(hou.text.expandString("$HFS"), "bin", "mplay")
    pattern = os.path.join(out_dir, "wedge.$F4.jpg")
    try:
        quiet = {} if VERBOSE else {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        subprocess.Popen([mplay, "-f", "1", str(len(legend)), "1", pattern], **quiet)
    except Exception as e:
        _log("could not launch mplay: %s" % e)

    _log(legend_txt)
    hou.ui.displayMessage(
        ("ERROR - partial result:\n%s\n\n" % error if error else "") +
        ("CANCELLED - partial result\n\n" if cancelled else "") +
        legend_txt + "\nImages: " + out_dir,
        title="Quick Wedge done",
    )
