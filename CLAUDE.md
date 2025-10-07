# CLAUDE.md

Git repo, one folder per Houdini project (`R&D/<project>/`, each is `$HIP`). These rules apply to all projects; a project's `CLAUDE.md` holds only what is specific to it. Add verified cross-project gotchas here (one line each, in the matching section); project facts go to the project file.

Use environment variables, not host paths (in Houdini/hython: `hou.text.expandString('$HFS')`).

## Files and storage

- `$HIP` holds only `.hip`, scripts and small data. Everything large or generated (downloads, caches, USD layers, textures, renders, flipbooks) goes under `$HIP_CACHE` (e.g. `usd/<dept>/`, `geo/<sim>/`, `render/<pass>/`); point every file-writing node there.
- `$HIP_CACHE` = `F:/home/houdini_cache/<hip name>` (e.g. `…/planets` for `planets.hip`), set with `set -g` inside each `.hip` (Aliases and Variables, not the shell env; nested `$HIPNAME` doesn't expand, write the name literally). Paths in the hip use `$HIP_CACHE/...` with no extra project subfolder. Scripts that write caches take the same value (e.g. from `scripts/.env`). Older projects (e.g. OceanCliff) still use a shared `F:\houdini_cache`.
- Texture names end with a colorspace suffix (`_srgb_tx`, `_Raw`, `_ACEScg`, …) for the OCIO file rules.
- `backup/`, `hda/backup/`: Houdini auto-backups; don't edit or commit.

## Tools

- Houdini 22.0.x at `$HFS` (not set in the shell; here `F:/Program Files/Side Effects Software/Houdini 22.0.<build>`): `bin/hython` (has PyOpenColorIO 2.5, OpenImageIO, pxr), `husk`, `iconvert`, `iinfo`. Prefs `$HOUDINI_USER_PREF_DIR` = `C:/Users/Admin/OneDrive/Documents/houdini22.0` (packages `htoa.json` with `HTOA_STARTUP_LOG 0` = no Arnold startup log, `fxhoudinimcp.json`); Houdini loads `houdini.env` from there, the repo-root `houdini.env` is only a copy. hython doesn't find these prefs unless `HOUDINI_USER_PREF_DIR` is set.
- HtoA 6.5.4 / Arnold 7.5.4 at `$HTOA_ROOT`; `kick`, `oiiotool`, `maketx` in `$HTOA_ROOT/scripts/bin`.
- Nuke 17.0 (OCIO 2.4.2), full version, not Indie (`--indie` blocks FlareSim and opening `.nk` headless). Headless needs `-i` (interactive licence): `Nuke17.0 -i -t script.py`, `Nuke17.0 -i -x comp.nk 1,12`. Nuke swallows bare numbers after the script as frame ranges. From TOPs, unset Houdini's Python for the job (`local_envunset` = `PYTHONHOME PYTHONPATH HOME` on the node): the Python vars crash Nuke at start, and Houdini's `HOME` (`OneDrive/Documents`) hides `~/.nuke` (`FlareSim: unknown command`). BlinkScript: build headless via `kernelSourceFile` + `reloadKernelSourceFile` (setting `kernelSource` + `recompile` compiles nothing); `float4` params get a colour picker, `float3` don't; helper functions need a single `return` (early returns were miscompiled to the last one).

## Working preferences (Houdini)

- Materials: MaterialX stdlib only, simple networks (no heavy math inside). Expose the tweakable inputs (Parameter VOPs → material `inputs:*`) and set values downstream with Edit Material Properties, one per material. With Karma + Arnold, one MaterialX network serves both (no Arnold shaders, no `arnold:surface`).
- Self-contained networks: logic and values live in the network that uses them, as regular parms on the node that uses each value (built-in parm first, spare parm on that node if none fits); TOP wedges export straight into those parms. No global `CONTROLS` nulls unless asked (hard to edit by hand). No `hou.session` / global hip scripts; materials never reference other nodes.
- One source of truth, referenced, never copied: prim paths come from node names (`/$OS`, `/cameras/$OS`, `/lights/$OS`, SOP Create `pathprefix /$OS`, Component Output `rootprim /$OS`); every other node points at them with relative `` `chs("../<node>/primpath")` `` (camera, dicing camera, patterns, reference paths). Defaults like Material Library `matpathprefix` stay, dependents build on them (`` `chs("../<lib>/matpathprefix")``chs("../<lib>/matnode1")` ``). File paths too: read a cache with `` `chs("<File Cache>/sopoutput")` `` (or `filepath1` of the Volume LOP that already does), never rebuild the path by hand.
- Assets are components built with the Component Builder nodes: Component Geometry (SOPs inside its `geo` subnet → `default`, low-res copy → `proxy` for the viewport) → Component Material (2nd input: Material Library with `matpathprefix /ASSET/mtl/` → Edit Material Properties) → Component Output named for the asset. The shot references them (Reference LOP, Reference Inputs, `primpath` `` `chs("../<asset>/rootprim")` ``); transforms, render geometry settings and layout act on the referenced root. Never save components to disk (the user does it by hand); `lopoutput` points to `$HIP_CACHE/usd/assets/`.
- Readable networks: descriptive node names (`OUT_<thing>` nulls end branches, `filecache_<thing>`, `editmaterialproperties_<thing>`), network boxes + sticky notes per department.
- Don't create new HDAs or `.hip` files unless asked; if an HDA seems worth it, offer it.
- Shot projects have a `Readme.md`: requirements (Houdini/Nuke versions, external assets/HDAs, `.hip` variables to set) and render steps (which TOP to cook, comp steps).
- Prefer built-in nodes and their parms over Python, raw USD attributes or custom scripts: search the node's parms (`hou.text.decodeParm` over `node.parms()`, `parm.containingFolders()`) and docs first. Python only for what nodes can't do.
- Debug on a reduced scene: prune to the affected part, close camera, low res/samples; ~1 min and a few GB per test; scale up after the cause is found. Render only the important region: a crop (e.g. a vertical strip across limb/terminator) with Karma Render Settings `dataWindowNDC1-4` (xmin, ymin, xmax, ymax, y up) + USD Render ROP `override_res specific` / `res_user1-2` / `outputimage`; put variants side by side.
- Temporary test changes in the live scene: one save/restore list (`try/finally`) per test, then read back the user's values; nested scripts sharing globals left parms unrestored once.

## LOP network layout (department layers in one network)

Scope: shot projects (final renders). R&D and asset projects (`R&D/*`, asset builds) only need the basics: storage, working preferences, Solaris performance, tidy organisation (named nodes, branches merged before camera/lights/render settings, caches for slow steps); skip the scene template, department sublayers and the TOP render chain unless asked.

Modelled on SideFX "Solaris: Working with USD" (assets → layout → animation → FX → lighting), but one artist, one network (references: `OceanCliff/shogun.hip`, `R&D/magical_fx/nebula.hip`):
- Scene skeleton first, ending in `OUT_scene_template`: a Primitive LOP `usd_scene_template` (Scope, kind group) creating `/assets/<group>`, `/layout`, `/cameras`, `/animation`, `/fx`, `/lights`, `/phantom`, `/holdout` (paths taken from the downstream nodes' pattern parms with `chs()`), then Render Geometry Settings on `/phantom` (render visibility `-primary`, light diffuse/specular scale 0) and `/holdout` (holdout mode 1, light scales 0), then a Prune deactivating `/assets`. Every branch writes under its department root.
- Assets are prototypes under `/assets/<group>` (Graft Stages); layout places them with Duplicate (`/assets/...` → `/layout/<group>`, transform on the node, `makeinstances 0`). Render layers (bg/mg/fg) get other layers as holdouts by duplicating `/layout/*` into `/holdout/$OS`; invisible shadow/light casters go under `/phantom`.
- Departments weakest → strongest, each a Sublayer LOP (Sublayer Type: Inputs; later inputs stronger) of its branches' `OUT_*` nulls: layout (template, static camera, environment, assets placed with references / Paint Instances / Duplicate) → animation (animated camera, animated Edit Material Properties) → FX → lighting → render. Materials sit in each element's branch (Material Library after its geometry).
- Start a department's own edits after a Layer Break so its layer holds only its opinions. Never flatten department layers (Stage Manager, Merge "Flatten Into First Input", Configure Layer "Flatten Input") unless intended: it bakes away the weaker layers.
- Proxies: author render + proxy geometry and set purpose with Configure Primitive (viewport shows proxy); lights can get a proxy shape too.
- Components: see Working preferences. VDB assets: Volume LOP (`filepath1` = `chs` of the File Cache `sopoutput`) grafted into the Component Geometry output (Graft Branches, `srcprimpath1` = `` `chs("../<volume>/primpath")` ``); the proxy is made inside Component Geometry from the same file (`` `chs("../../../../<volume>/filepath1")` `` → VDB Resample → Convert VDB to polygons). Palettes = Edit Material Properties variants feeding Component Material, chosen with a Switch.
- Large VDB sims: build and cache in SOPs (`/obj/<sim>`, values such as resolution and particle separation on the nodes that use them), File Cache SOP → `$HIP_CACHE/geo/$HIPNAME.<node>` (time dependent off for static volumes); LOPs read the cached `.vdb` directly with a Volume LOP (no SOP Import of heavy volumes). TOPs cook the cache chain with ROP Fetch nodes in dependency order and a Wait for All before the USD output/render.
- Slow or heavy USD: cache to `$HIP_CACHE/usd/<dept>/` and load back — File Cache LOP for static/per-frame layers, Geometry Clip Sequence for animated meshes (clips + manifest + topology), USD Export SOP for sim output (sublayered back), File Cache SOP (`$HIP_CACHE/geo/<sim>/`) for sims. Animated USD from a File Cache LOP failed; write it from TOPs as a single work item. Solaris can sublayer/reference `.bgeo` directly (attribute import via USD Configure SOP).

## Rendering and TOPs (shot projects)

- Each render pass: Karma Render Properties LOP named for the pass, at the end of its branch (holdout passes: Render Geometry Settings holdout + holdout material, prune what isn't needed). Picture `$HIP_CACHE/render/$HIPNAME.$OS/$HIPNAME.$OS.$F4.exr`; camera via `chs("../<camera>/primpath")`; resolution on the render settings node (aperture/resolution of a real camera, e.g. vfxcamdb.com); dicing camera = render camera; extra AOVs as needed (CryptoMaterial, hitP). A USD Render ROP after it for interactive renders.
- Batch renders in `/tasks/topnet1`: per pass a ROP USD Output TOP (same name as the LOP node, `loppath /stage/$OS`, `lopoutput $HIP_CACHE/usd/top/$HIPNAME.$OS/$OS.usd`, single task) → USD Render TOP (Karma XPU, output `$HIP_CACHE/render/$HIPNAME.<pass>/$HIPNAME.<pass>.<F4>.exr`, scheduler `localscheduler_single` so renders run one at a time; all frames in one job by default; batches of ~10 frames only if the single job runs out of memory). Cache steps upstream as ROP Fetch TOPs (wedged where needed); external inputs (maps, star maps) via Download File TOPs into `$HIP_CACHE`. A separate ROP USD Output for the camera (`OUT_camera`) for comp/other apps. Render layers (bg/mg/fg/…) are separate passes comped in Nuke.
- End of the graph: Wait for All → Filter by State → `output0` (cook target) plus utility Python Script TOPs: `display_finished_message` (`hou.ui.displayMessage("Tasks finished")`), `shutdown_win` (`os.system("shutdown -s -t 120")`); unconnected `shutdown_abort_win` (`shutdown -a`) to cancel. Headless overnight cook: a `topcook.bat` running `hython $HFS/houdini/python3.Xlibs/pdgjob/topcook.py --hip <hip> --toppath /tasks/topnet1/output0`.
- TOP cache mode Automatic (verified): ROP USD Output reuses an existing `.usd` even when the scene changed (delete it or use Write Files); ROP Fetch with Evaluate Using = ROP Node Configuration never skips (no expected outputs, so it re-sims). For sims use Evaluate Using = Frame Range with `range1-3` = `ch(chs("roppath") + "/f1")` (`/f2`, `/f3`; the File Cache range) and Cook Frames as Single Work Item on: it skips when all frames exist, re-sims everything if one is missing. It does not notice changed sim parms: delete the files to rebuild.
- Every TOP that writes files reuses them by default: cache mode Automatic (not Write Files) plus known outputs. Generic Generator: Expected Outputs From = File List; without it the job always re-runs. Existing files skip the job; when an upstream item writes new files, everything downstream re-runs (also through Wait for All), so one Write Files node upstream defeats the reuse. Changed settings, scripts or `.nk` files are not noticed: delete the outputs (or cook once with Write Files). Exception: scripts with their own request check (`--skip-existing`) keep it, without expected outputs.
- One path per TOP, set once and referenced: a single file lives in `expectedoutputfile1` and the command reads `` `chs("expectedoutputfile1")` ``; a sequence lives in a spare parm `output` (`….%04d.exr`), read by the command (`` `chs("output")` ``) and by downstream nodes (`` `chs("../<node>/output")` ``). For a sequence rendered in order by one job, expect its last frame: `` `strreplace(chs("output"), "%04d", padzero(4, ch("f2")))` `` (a missing earlier frame, or a shorter range than on disk, isn't noticed). With several jobs per node use the job's own last frame (`@pdg_index` works in parm expressions).
- Comp in Nuke (`nuke/` in the project; layout below), ffmpeg for video. Videos go to `$HIP_CACHE/videos/$HIPNAME.$OS.mp4`, not under `render/`.

## Nuke comp layout (reference: `R&D/planets/nuke/planets.nk`)

Studio-style, sized for one artist; built-in nodes plus Stamps for the inputs.
- Vertical spine (B pipe) at x = 0, read top to bottom: the light path of a real camera:
  1. Scene: CG, sky behind it, sun/lights at real (HDR) brightness, so later steps can key on brightness. Motion blur belongs to the elements (renderer, per-element vectors) even though a shutter acts later; give every element the same shutter, never blur again at the sensor.
  2. Lens: optics on the scene (distortion, CA, defocus, vignette), then light scattered in the glass, added on top undistorted: ghosts, sun glare, glow. Glare positions must include the lens distortion; glow is keyed from the lens image.
  3. Sensor: exposure → halation (keyed from everything that reaches the sensor, limited at saturation) → roll-off/clip → noise last. Then output.
  Merges sit on the spine, named for what they add (`add_<layer>`); A inputs come in horizontally from a Dot. Merge order in a layer: base first, a staircase of merges walking towards the spine.
- One backdrop per layer with a short white title (size 42), colour by role: inputs/shot data green, background blue, light/lens brown, camera slate, output red, checks grey. No overlaps, nothing crossing an edge.
- Paths (default for every new `.nk`): set Project Settings → `project directory` to `[expr {[info exists ::env(HIP_CACHE)] ? $::env(HIP_CACHE) : "F:/home/houdini_cache/<hip name>"}]` (TOP jobs pass the hip's value, else the default) and use paths relative to it in all Read/Write/Camera/light file knobs (`render/<pass>/...`, `textures/...`). No custom root path knobs, no env lookups in the nodes.
- Inputs: all Reads, cameras and shot data in one INPUTS backdrop at the top; each source gets a Stamps Anchor below it, layers start from a wired Stamp (`Stamp_<source>_<layer>`, hidden pipe). Real pipes stay visible inside a layer, on the spine and where the main CG enters it; don't stamp one layer's result into another without marking the dependency.
- Stamps (github.com/adrianpueyo/Stamps, user's fork v1.2 in `~/.nuke/plugins/Stamps`, works in Nuke 17): F8 on a node = anchor + stamp, F8 on an anchor or stamp = another stamp. Rename with the anchor's Title, not its node name (bug: `anchorKnobChanged` raises an error). Stamps are plain NoOp/PostageStamp nodes: batch renders don't need the plugin. Not for `Camera4` (its stamp comes out unconnected): cameras are read through expressions. From a script: `import stamps; a = stamps.anchor(title=..., tags=...)`, name it and set its input, then `stamps.wired(a)`.
- A layer is self-contained: source → process → `color`/`gain` on its nodes → cache → Dot → merge. Shared values live on one node of the layer and its siblings reference that node (keeps the green expression links short). New layer = new backdrop + merge on the spine.
- Layer cache = Group `cache_<layer>` at the end of the layer (copy one from the reference): button renders the Write inside in a fresh Nuke process → `$HIP_CACHE/render/<nk>.nuke_precomp/<node>/`, `use cache` switches a Read in (node turns red). Batch renders stay live unless `also in batch renders` is on; a missing cache frame stops the render.
- Practice from Trixter ("Shot Comp Start to Final") and Image Engine (CompCast EP05), from the transcripts:
  - Put new corrections after a layer's cache (live, fast); once approved, move them above it and render the cache again.
  - All Reads at the top, each source read once (mixed versions otherwise). Keep one main branch of plain merges, so layers can be reordered freely; no corrections on it.
  - Build layers separately, do their interaction (light wrap, glass, distortion) just before the merge. A layer that needs another layer's result: use the source's alpha instead if possible; if not, mark it with a big red backdrop (its cache goes stale when the other changes).
  - One glow at the end for the whole light sum, not one per element. Lens flare and dirt after it, grain last.
  - Approve the look on one frame before rendering the range. Heavy shot: split into scripts (e.g. sky / background / final), each reading the others' latest render as context.
  - FX/lighting slap comps: rebuild them in this structure first, then match their look; many stacked colour corrections usually collapse into one Grade + Saturation.
- `nuke -x` runs every enabled Write (inside Groups not tested): keep extra Writes disabled by expression (cache Writes: `![info exists env(COMP_CACHE)]`).
- One Viewer with the layers on keys 1–9 (`hide_input` on), a README sticky at the top left (how to tweak, cache, expand; viewer keys).
- Refactors: compare pixels before/after (32-bit EXR, several frames, a real `-x` run) and check node positions from a script. Layout work: Nuke's DAG is OpenGL (Qt grabs are black) and screen grabs catch other windows, so don't screenshot it.

## Solaris performance (SideFX Performance Tips)

- Few, consolidated Mesh prims (GeomSubsets for per-part materials) beat thousands of siblings. Import only needed SOP attributes.
- Author settings high in the hierarchy: Render Geometry Settings are inherited primvars, purpose too; avoid patterns that traverse every gprim. Use Selection Rules over collections inside Houdini.
- Avoid unnecessary time dependency (re-cooks; USD Render ROP writes a temp USD for husk); Cache LOP after animated parts.
- Layer colour changes in the node graph mark new layers/composition cost. If a long single layer gets slow, a Configure Layer starts a fresh one. Merges of heavily composed inputs can bottleneck.
- To lighten a heavy scene prefer payload unloading (Sublayer / Configure Stage, prefs) or visibility over (de)activation, which forces recomposition. Population masks hide prims completely.
- Scene Graph Tree/Details compose the stage at the selected node: select light nodes in heavy scenes. Inside SOP Create/Modify: hide Solaris panes or end with an Output→Null to stop re-translation per tweak.
- Python LOP: Sdf API in `Sdf.ChangeBlock()` is much faster; `hou.LopSelectionRule` for prim patterns; Python loops beat For Each blocks.
- Viewport: set the Scene Polygon limit for distance culling.

## Color management

- `$OCIO`: ACES 2.0 studio config, OCIO profile 2.4 (newest Nuke 17 reads), built from OpenColorIO-Config-ACES (local branch `custom` from `v3.0.0`, `studio-config-v3.0.0_aces-v2.0_ocio-v2.4.ocio`). Rendering space ACEScg; views `ACES 2.0 - SDR 100 nits (Rec.709)` etc.; default display `sRGB - Display`. Local edits: roles `default_byte/float/sequencer`, `Gamma2.2` alias (Nuke), `file_rules`.
- `file_rules` are generated: edit `custom/build_file_rules.py` in the config repo, run `hython build_file_rules.py` (`--check` only checks). Space = last word of the file name before UDIM/frame + extension, case-insensitive (`_Raw`, `_ACEScg`, `_srgb_tx`, `_lin_srgb`; data maps `_Normal`, `_Height`, `_Roughness`, `_Metallic`, `_AO`, `_Mask` → Raw); fallbacks exr → ACEScg, 8-bit → sRGB - Texture, hdr → Linear Rec.709.
- Rules are case-sensitive and match the whole path; Houdini/Karma ignore catch-all `pattern: "*"` (falls back to lin_rec709), so all rules are regex.
- Karma (`auto`) and Nuke Read (`default`) honour file rules; Arnold 7.5.4 doesn't (8-bit → sRGB, float → rendering space): set `color_space` on Arnold image nodes for 8-bit data maps or non-ACEScg EXRs. `$OCIO` overrides Arnold's `color_manager_ocio.config`.

## Karma vs Arnold (verified)

- Dome light Texture Format `latlong`; Arnold mis-maps lat-long HDRIs on `automatic` (sun ~90° off, ~1.75× bright).
- Author a camera aperture matching the output aspect (Karma conforms square apertures, Arnold doesn't).
- Karma XPU metals slightly lighter than Arnold: expected.
- Arnold GPU: missing UDIM tile → red shader (Hydra ignores `arnold:global:error_color_bad_texture`), so no missing tiles; no CPU fallback/geometry streaming → heavy displacement can crash (VRAM); speckle at default AA is noise (clean at AA 8).
- RenderSettings Arnold options: Hydra/husk/HtoA use `arnold:global:<opt>`, kick uses `arnold:<opt>` (HtoA's LOP writes only the first; author both for kick).
- Arnold viewport keeps its render device until the delegate restarts (switch to VK and back). Arnold can't read `.rat` (`iconvert` it).

## Headless (hython / husk / kick)

- Edit scenes with Houdini closed: `hython script.py` → `hou.hipFile.load()`, edit, `hou.hipFile.save()`. Cook TOPs: `node.cookWorkItems(block=True)`.
- Karma: `husk --renderer BRAY_HdKarmaXPU --res 640 360 -o out.exr scene.usda` (export with `node.stage().Flatten().Export()`), or `rop.render()` on the USD Render ROP from hython (needed for SOP volumes, which export as `op:` paths).
- Hydra Arnold: husk `--renderer HdArnoldRendererPlugin` from a hython whose `HOUDINI_USER_PREF_DIR` has the htoa package (`subprocess`, `os.environ`); plain shell husk fails. kick: `kick -i scene.usda -o out.exr -dw -dp`. HtoA LOPs can't be built headless (`ai.dll` won't load in hython).
- Git Bash mangles path-like args (`/stage/...`, `/f/...`): `MSYS_NO_PATHCONV=1` and `F:/...` paths.
- Image checks: hython's OpenImageIO + PyOpenColorIO (`ImageBufAlgo.ociodisplay`); HtoA `oiiotool` has no OCIO; `iconvert` for `.rat`.

## Houdini Python API gotchas

- `parm.set(v)` follows channel references, and a string parm whose whole value is `` `chs("../x/p")` `` is one: retargeting it writes into `x/p` instead. Pass `follow_parm_reference=False`.
- Component Material: `` `lopinputprims('.', 0)` `` gives `/ASSET/geo`, so per-part bindings are `` `lopinputprims('.', 0)`/*/<name> `` (matches `render/<name>` and `proxy/<name>`); SOP prims are named by the `name` attribute (none → `shape`).
- `parm.setExpression(e)` keeps the parm's previous expression language: pass `hou.exprLanguage.Hscript`/`Python` explicitly. Hscript trig takes/returns degrees.
- Python Script LOP code is a string parm: `$VAR` in it expands (even in comments). Parm Python expressions don't expand.
- Expose a material input: `vop.insertParmGenerator(input, hou.vopParmGenType.Parameter, False)`, then set `parmname`/`parmlabel`; only Parameter VOPs wired into an output path become material `inputs:*`.
- Edit Material Properties: set `primpattern`, cook, then `createparms.pressButton()` (creates parms only for promoted inputs, see below; older nodes have encoded names, map with `hou.text.decodeParm()` (`inputs:<name>`, `inputs:<name>_control` = `set`)).
- Karma Material Builder: Material Library → `createNode('subnet')` → `voptoolutils._setupMtlXBuilderSubnet(subnet_node=..., mask=voptoolutils.KARMAMTLX_TAB_MASK, folder_label='Karma Material Builder')` (hython only, not via MCP). Material Library built in Python: set `assign<N> = 1` explicitly (slot 1 came out unassigned).
- Ramps can't be exposed as material inputs (`rampparm`, `mtlxcurveadjust`, `hmtlxrampf` don't become `inputs:*`, so Edit Material Properties can't set them): shape values with `mtlxrange` (inlow/inhigh/gamma/outlow/outhigh, `doclamp` 0) instead.
- Edit Material Properties `createparms` (C++, no callback) builds parms from the Material Builder's promoted parms (Parameter VOP Scope = Subnet, `parmscope subnet`), named like them (`scattering`, `scattering_control`), not from the USD `inputs:*`; inputs that are only shader parms get no parm. To add inputs later: promote them, `removeSpareParms()`, press the button, set the old values back.
- Physical RGB coefficients from papers (Rayleigh, ozone, …) are Rec.709 values: convert to ACEScg (OCIO `Linear Rec.709 (sRGB)` → `ACEScg`) before use, or saturated blues render violet.
- Karma `kma_volume`: extinction = scattering + absorption (coefficients per unit length, no density input); shadow rays from distant lights are attenuated by it (verified on XPU). Optically thin + high anisotropy scattering is very noisy (rare bright hits); emission is integrated along the ray (noise-free), so fake thin glow layers as emission × phase function (`mtlxviewdirection` · sun direction works in XPU volumes).
- Edit Material Properties: vector inputs are parm tuples; decode `parmTuple.name()`, not component parm names, when reading/restoring values.
- hython puts the script's folder on `sys.path`: don't name scratch scripts like Houdini modules (`dbg.py` broke the shader translator import).
- `mtlximage` has no UV tiling/offset inputs: use `mtlxplace2d` (`operationorder` 1 = TRS: uv' = (uv − offset)/scale, pivot 0).
- Render Settings LOPs: Y resolution is locked to the camera aspect: `res_mode = manual`, then `lock(False)` + `deleteAllKeyframes()` before setting.
- SOP Create LOP: prims land under `pathprefix` (default `/$OS`), not `primpath`; set both.
- Type names ≠ labels: UV Texture SOP `texture`, distant light LOP `distantlight::2.0`; USD Render ROP has no display flag.
- LOP Import SOP with purpose `guide` (e.g. component `simproxy`): the packed prims' `bounds` intrinsic is empty; Unpack USD to polygons (then Pack by name) to measure them. Point Instancer LOP: Explore Variants (Duplicate, At Origin) on input 2 gives one prototype per variant; `protopattern` `` `lopinputprims('.', 1)` ``, String Attribute `protoname` = full prototype source path works.
- SOP volumes → separate USD Volume prims: string prim attribute `usdvolumepath` (e.g. `/volume_upper`, under the import's path prefix) on every VDB; `name`/`path` don't split them.
- Duplicate LOP: `ncy` counts the source; `makeinstances = 0` to bind materials per copy.
- VEX `texture()` doesn't expand `<UDIM>`: pick the tile file (1001 + floor(u) + 10·floor(v)) and sample the fractional uv.
- Pyro Solver SOP keeps its sim cache across parm changes in hython: `parm("resimulate").pressButton()` before re-cooking.
- For Each LOP: loop body is Begin Context Options Block → nodes → For Each's 3rd input (1st = incoming stage); `` `@ITERATIONVALUE` `` in string parms.
- Attribute Noise SOP (`attribnoise::2.0`): a new attribute is a vector unless `attribtype = 0` (Float); Element Scale (per-axis stretch) only applies with `elementsizetype = 1`.
- Cloud SOP (`cloud::2.0`): `uniformsamples = size` for `divsize` as voxel size (default derives it from samplediv); density multiplier defaults to 10.
- Attribute from Volume creates a 3-float attribute by default: set `size 1` for scalar fields (else `@attr` reads 0 in VEX).
- Dendritic/branching masks: HeightField Erode → Mask by Concavity (channels); Erode 3.0's `flow` layer is slope sheet flow, not a channel network. Erosion features scale with grid spacing: build small (e.g. 1/100) and scale the result.
- Karma `volumelimit` defaults to 0 (single scattering): dense clouds render dark grey; ~8 for white clouds.
- `createDigitalAsset` on Material Libraries with `matnode = *`: `ignore_external_references=True`, `create_backup=False`.
- Download File TOP / Python `urlopen` fail on some hosts (svs.gsfc.nasa.gov) with "certificate has expired" (Windows root store, not the user agent): use `curl` in a Generic Generator with an expected output file.

## Houdini MCP server

- FXHoudini-MCP via the `fxhoudinimcp.json` package; start with `run_mcp.bat` (stdio). Needs Houdini running with the project `.hip` open. Prefer MCP or hython over parsing `.hip` files.
- Long cooks/sims/renders: watch system RAM; at ≥ 95 % kill Houdini (`taskkill /F /IM houdini.exe`), restart it with MCP, and lower the settings (resolution, voxel size, frame range) before retrying. Reading `.geometry()` of a node downstream of an uncached sim cooks the whole sim: check for File Caches first.
- HTTP bridge (port 8100) runs on Houdini's main thread: `hdefereval` through it deadlocks, `_setupMtlXBuilderSubnet` crashed it. Keep bridge calls to small reads/parm sets; build nodes in hython with Houdini closed. Exceptions that worked: creating MaterialX VOPs with `createNode` and `rop.render()` of crop test renders (10–120 s, blocks the UI meanwhile). Call it without the MCP client: POST `http://127.0.0.1:8100/api`, form field `json` = `["mcp.execute", [], {"command": "code.execute_python", "params": {"code": ...}, "request_id": ...}]`.

## Git

- The user does all git operations. Don't commit, amend, push, stage or gc; don't offer to. GitHub is a backup (work folded into the last commit, force-pushed with `R&D/amend_commit.bat`).
- Only `.hip` and small project files in the repo; save the scene before the user syncs.
