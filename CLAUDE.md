# CLAUDE.md

Git repo, one folder per Houdini project (`R&D/<project>/`, each is `$HIP`). These rules apply to all projects; a project's `CLAUDE.md` holds only what is specific to it. Add verified cross-project gotchas here (one line each, in the matching section); project facts go to the project file.

Use environment variables, not host paths (in Houdini/hython: `hou.text.expandString('$HFS')`).

## Files and storage

- `$HIP` holds only `.hip`, scripts and small data. Everything large or generated (downloads, caches, USD layers, textures, renders, flipbooks) goes under `$HIP_CACHE` (e.g. `usd/<dept>/`, `geo/<sim>/`, `render/<pass>/`); point every file-writing node there.
- `$HIP_CACHE` = `F:/home/houdini_cache/<hip name>` (e.g. `…/planets` for `planets.hip`), set with `set -g` inside each `.hip` (Aliases and Variables, not the shell env; nested `$HIPNAME` doesn't expand, write the name literally). Paths in the hip use `$HIP_CACHE/...` with no extra project subfolder. Scripts that write caches take the same value (e.g. from `scripts/.env`). Older projects (e.g. OceanCliff) still use a shared `F:\houdini_cache`.
- Texture names end with a colorspace suffix (`_srgb_tx`, `_Raw`, `_ACEScg`, …) for the OCIO file rules.
- `backup/`, `hda/backup/`: Houdini auto-backups; don't edit or commit.

## Tools

- Houdini 22.0.x at `$HFS` (not set in the shell; here `F:/Program Files/Side Effects Software/Houdini 22.0.<build>`): `bin/hython` (has PyOpenColorIO 2.5, OpenImageIO, pxr), `husk`, `iconvert`, `iinfo`. Prefs `$HOUDINI_USER_PREF_DIR` (packages `htoa.json`, `fxhoudinimcp.json`); shared env in repo-root `houdini.env`.
- HtoA 6.5.4 / Arnold 7.5.4 at `$HTOA_ROOT`; `kick`, `oiiotool`, `maketx` in `$HTOA_ROOT/scripts/bin`.
- Nuke 17.0 (OCIO 2.4.2), Indie: `Nuke17.0 --indie -t script.py`.

## Working preferences (Houdini)

- Materials: MaterialX stdlib only, simple networks (no heavy math inside). Expose the tweakable inputs (Parameter VOPs → material `inputs:*`) and set values downstream with Edit Material Properties, one per material. With Karma + Arnold, one MaterialX network serves both (no Arnold shaders, no `arnold:surface`).
- Self-contained networks: logic and values live in the network that uses them (node parms, spare parms, local expressions; a `CONTROLS` null per network for shared values like frame range, resolution, wedge counts). No `hou.session` / global hip scripts; materials never reference other nodes.
- Readable networks: descriptive node names (`OUT_<thing>` nulls end branches, `filecache_<thing>`, `editmaterialproperties_<thing>`), network boxes + sticky notes per department.
- Don't create new HDAs or `.hip` files unless asked; if an HDA seems worth it, offer it.
- Shot projects have a `Readme.md`: requirements (Houdini/Nuke versions, external assets/HDAs, `.hip` variables to set) and render steps (which TOP to cook, comp steps).
- Prefer built-in nodes and their parms over Python, raw USD attributes or custom scripts: search the node's parms (`hou.text.decodeParm` over `node.parms()`, `parm.containingFolders()`) and docs first. Python only for what nodes can't do.
- Debug on a reduced scene: prune to the affected part, close camera, low res/samples; ~1 min and a few GB per test; scale up after the cause is found.

## LOP network layout (department layers in one network)

Scope: shot projects (final renders). R&D and asset projects (`R&D/*`, asset builds) only need the basics: storage, working preferences, Solaris performance, tidy organisation (named nodes, branches merged before camera/lights/render settings, caches for slow steps); skip the scene template, department sublayers and the TOP render chain unless asked.

Modelled on SideFX "Solaris: Working with USD" (assets → layout → animation → FX → lighting), but one artist, one network (references: `OceanCliff/shogun.hip`, `R&D/magical_fx/nebula.hip`):
- Scene skeleton first, ending in `OUT_scene_template`: a Primitive LOP `usd_scene_template` (Scope, kind group) creating `/assets/<group>`, `/layout`, `/cameras`, `/animation`, `/fx`, `/lights`, `/phantom`, `/holdout` (paths taken from the downstream nodes' pattern parms with `chs()`), then Render Geometry Settings on `/phantom` (render visibility `-primary`, light diffuse/specular scale 0) and `/holdout` (holdout mode 1, light scales 0), then a Prune deactivating `/assets`. Every branch writes under its department root.
- Assets are prototypes under `/assets/<group>` (Graft Stages); layout places them with Duplicate (`/assets/...` → `/layout/<group>`, transform on the node, `makeinstances 0`). Render layers (bg/mg/fg) get other layers as holdouts by duplicating `/layout/*` into `/holdout/$OS`; invisible shadow/light casters go under `/phantom`.
- Departments weakest → strongest, each a Sublayer LOP (Sublayer Type: Inputs; later inputs stronger) of its branches' `OUT_*` nulls: layout (template, static camera, environment, assets placed with references / Paint Instances / Duplicate) → animation (animated camera, animated Edit Material Properties) → FX → lighting → render. Materials sit in each element's branch (Material Library after its geometry).
- Start a department's own edits after a Layer Break so its layer holds only its opinions. Never flatten department layers (Stage Manager, Merge "Flatten Into First Input", Configure Layer "Flatten Input") unless intended: it bakes away the weaker layers.
- Proxies: author render + proxy geometry and set purpose with Configure Primitive (viewport shows proxy); lights can get a proxy shape too.
- Component layout (built by hand, Component Builder style), e.g. a subnet per VDB asset with parms `name`, `filepath1` (`chs` to the SOP File Cache's `sopoutput`), `voxelscale`; copies are node references of the first: Volume LOP → `/<name>/geo/render` (purpose render, `proxyPrim` → proxy); SOP Create proxy (bounds/low-res) → `/<name>/geo/proxy` (purpose proxy); Graft Branches the shared Material Library into `/<name>/mtl/`; Assign Material on `/<name>/geo`; Configure Primitive: `/<name>/*`, `/<name>/geo/*` Scope, `/<name>` kind component. Look per component: Edit Material Properties on `` `lopinputprims('.', 0)`/mtl/* ``; palettes = Edit Material Properties variants of the shared material, chosen with a Switch.
- Large VDB sims: build and cache in SOPs (`/obj/<sim>`, `CONTROLS` null with a high/low-res toggle and particle separation), File Cache SOP → `$HIP_CACHE/geo/$HIPNAME.<node>` (time dependent off for static volumes); LOPs read the cached `.vdb` directly with a Volume LOP (no SOP Import of heavy volumes). TOPs cook the cache chain with ROP Fetch nodes in dependency order and a Wait for All before the USD output/render.
- Slow or heavy USD: cache to `$HIP_CACHE/usd/<dept>/` and load back — File Cache LOP for static/per-frame layers, Geometry Clip Sequence for animated meshes (clips + manifest + topology), USD Export SOP for sim output (sublayered back), File Cache SOP (`$HIP_CACHE/geo/<sim>/`) for sims. Animated USD from a File Cache LOP failed; write it from TOPs as a single work item. Solaris can sublayer/reference `.bgeo` directly (attribute import via USD Configure SOP).

## Rendering and TOPs (shot projects)

- Each render pass: Karma Render Properties LOP named for the pass, at the end of its branch (holdout passes: Render Geometry Settings holdout + holdout material, prune what isn't needed). Picture `$HIP_CACHE/render/$HIPNAME.$OS/$HIPNAME.$OS.$F4.exr`; camera via `chs("../<camera>/primpath")`; resolution from `CONTROLS` (aperture/resolution of a real camera, e.g. vfxcamdb.com); dicing camera = render camera; extra AOVs as needed (CryptoMaterial, hitP). A USD Render ROP after it for interactive renders.
- Batch renders in `/tasks/topnet1`: per pass a ROP USD Output TOP (same name as the LOP node, `loppath /stage/$OS`, `lopoutput $HIP_CACHE/usd/top/$HIPNAME.$OS/$OS.usd`, single task) → USD Render TOP (Karma XPU, output `$HIP_CACHE/render/$HIPNAME.<pass>/$HIPNAME.<pass>.<F4>.exr`, scheduler `localscheduler_single` so renders run one at a time; all frames in one job by default; batches of ~10 frames only if the single job runs out of memory). Cache steps upstream as ROP Fetch TOPs (wedged where needed); external inputs (maps, star maps) via Download File TOPs into `$HIP_CACHE`. A separate ROP USD Output for the camera (`OUT_camera`) for comp/other apps. Render layers (bg/mg/fg/…) are separate passes comped in Nuke.
- End of the graph: Wait for All → Filter by State → `output0` (cook target) plus utility Python Script TOPs: `display_finished_message` (`hou.ui.displayMessage("Tasks finished")`), `shutdown_win` (`os.system("shutdown -s -t 120")`); unconnected `shutdown_abort_win` (`shutdown -a`) to cancel. Headless overnight cook: a `topcook.bat` running `hython $HFS/houdini/python3.Xlibs/pdgjob/topcook.py --hip <hip> --toppath /tasks/topnet1/output0`.
- Comp in Nuke (`nuke/` in the project), ffmpeg for video.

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

- `parm.setExpression(e)` keeps the parm's previous expression language: pass `hou.exprLanguage.Hscript`/`Python` explicitly. Hscript trig takes/returns degrees.
- Python Script LOP code is a string parm: `$VAR` in it expands (even in comments). Parm Python expressions don't expand.
- Expose a material input: `vop.insertParmGenerator(input, hou.vopParmGenType.Parameter, False)`, then set `parmname`/`parmlabel`; only Parameter VOPs wired into an output path become material `inputs:*`.
- Edit Material Properties: set `primpattern`, cook, then `createparms.pressButton()` (creates parms only for exposed inputs); names are encoded, map with `hou.text.decodeParm()` (`inputs:<name>`, `inputs:<name>_control` = `set`).
- Karma Material Builder: Material Library → `createNode('subnet')` → `voptoolutils._setupMtlXBuilderSubnet(subnet_node=..., mask=voptoolutils.KARMAMTLX_TAB_MASK, folder_label='Karma Material Builder')` (hython only, not via MCP). Material Library built in Python: set `assign<N> = 1` explicitly (slot 1 came out unassigned).
- Ramps can't be exposed as material inputs (`rampparm`, `mtlxcurveadjust`, `hmtlxrampf` don't become `inputs:*`, so Edit Material Properties can't set them): shape values with `mtlxrange` (inlow/inhigh/gamma/outlow/outhigh, `doclamp` 0) instead.
- Edit Material Properties: vector inputs are parm tuples; decode `parmTuple.name()`, not component parm names, when reading/restoring values.
- hython puts the script's folder on `sys.path`: don't name scratch scripts like Houdini modules (`dbg.py` broke the shader translator import).
- `mtlximage` has no UV tiling/offset inputs: use `mtlxplace2d` (`operationorder` 1 = TRS: uv' = (uv − offset)/scale, pivot 0).
- Render Settings LOPs: Y resolution is locked to the camera aspect: `res_mode = manual`, then `lock(False)` + `deleteAllKeyframes()` before setting.
- SOP Create LOP: prims land under `pathprefix` (default `/$OS`), not `primpath`; set both.
- Type names ≠ labels: UV Texture SOP `texture`, distant light LOP `distantlight::2.0`; USD Render ROP has no display flag.
- Duplicate LOP: `ncy` counts the source; `makeinstances = 0` to bind materials per copy.
- VEX `texture()` doesn't expand `<UDIM>`: pick the tile file (1001 + floor(u) + 10·floor(v)) and sample the fractional uv.
- Pyro Solver SOP keeps its sim cache across parm changes in hython: `parm("resimulate").pressButton()` before re-cooking.
- For Each LOP: loop body is Begin Context Options Block → nodes → For Each's 3rd input (1st = incoming stage); `` `@ITERATIONVALUE` `` in string parms.
- Cloud SOP (`cloud::2.0`): `uniformsamples = size` for `divsize` as voxel size (default derives it from samplediv); density multiplier defaults to 10.
- Karma `volumelimit` defaults to 0 (single scattering): dense clouds render dark grey; ~8 for white clouds.
- `createDigitalAsset` on Material Libraries with `matnode = *`: `ignore_external_references=True`, `create_backup=False`.

## Houdini MCP server

- FXHoudini-MCP via the `fxhoudinimcp.json` package; start with `run_mcp.bat` (stdio). Needs Houdini running with the project `.hip` open. Prefer MCP or hython over parsing `.hip` files.
- HTTP bridge (port 8100) runs on Houdini's main thread: `hdefereval` through it deadlocks, `_setupMtlXBuilderSubnet` crashed it. Keep bridge calls to small reads/parm sets; build nodes in hython with Houdini closed.

## Git

- The user does all git operations. Don't commit, amend, push, stage or gc; don't offer to. GitHub is a backup (work folded into the last commit, force-pushed with `R&D/amend_commit.bat`).
- Only `.hip` and small project files in the repo; save the scene before the user syncs.
