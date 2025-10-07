"""High-res ground (colour + elevation) for the hero / context squares via Google Earth Engine.

Same squares, grid and Earth-UV placement as ee_clouds.py (pass the same --lat/--lon/--size-km/--res/
--context-km/--context-res), so the ground sits exactly under the cloud patches. Blends over the
global Blue Marble UDIMs (earth_global.py) in the earth material.

Colour: Sentinel-2 L2A surface reflectance (COPERNICUS/S2_SR_HARMONIZED, B4/B3/B2), every scene in
--start..--end within --months and under --max-cloud %, masked by Cloud Score+ (cs_cdf >= --cs), median.
Linear reflectance = linear Rec.709 albedo, times a per-channel gain that matches the global Blue
Marble (July) over the land of the context patch (--match 0 to keep plain reflectance). Open ocean far
from land has no Sentinel-2 data, and S2 open water is brighter than the global ocean: the colour
weight is S2 data x land (+ --coast-km) x edge feather, so open ocean shows the global map.
Elevation: Copernicus DEM GLO-30 (COPERNICUS/DEM/GLO30_2024_1), land only (< 0 -> 0), stored like the
global GEBCO map: 0..1 = 0..6400 m.

Run with the project venv from $HIP (EE_PROJECT / HIP_CACHE from env or scripts/.env):
  .venv/Scripts/python.exe scripts/ee_ground.py --name gulf_of_alaska_150 --lat 58.5 --lon -150 \
      --size-km 150 --res 20 --context-km 1600 --context-res 125
TOP: /tasks/top/fetch_ground (parms referenced from fetch_clouds).

Outputs in --out (default $HIP_CACHE/textures/earth/ground), stem ground_<name>; UDIM sets as in ee_clouds.py:
  <stem>_lin_srgb.<UDIM>.exr            hero RGB colour, A weight (S2 data x edge feather)
  <stem>_elev_Raw.<UDIM>.exr            hero R elevation (0..1 = 0..6400 m), G weight (edge feather)
  <stem>_context_lin_srgb.<UDIM>.exr    context, same channels
  <stem>_context_elev_Raw.<UDIM>.exr
  <stem>_preview.jpg                    hero colour | context colour (sRGB)
  <stem>.json                           request, placement (mtlx block: place2d offset/scale per patch), gain
  raw caches for --reprocess:           <stem>_bands_Raw.exr, <stem>_context_bands_Raw.exr (R,G,B,n,elev)
Speed: ~15 s per 512^2 tile on EE; 150 km @ 20 m ~5 min, 1600 km @ 125 m ~15 min (12 workers).
"""

import argparse
import glob
import json
import math
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ee  # noqa: E402

from ee_clouds import (CSPLUS, aoi_of, box_blur, download, resize, smoothstep, earth_uv, edge_feather, ee_init, load_dotenv,  # noqa: E402
                       make_grid, read_exr, strip_weight, udim_place2d, write_exr, write_jpg, write_udim)

S2_SR = "COPERNICUS/S2_SR_HARMONIZED"
DEM = "COPERNICUS/DEM/GLO30_2024_1"
RAW_BANDS = ["R", "G", "B", "n", "elev"]
ELEV_MAX_M = 6400.0  # same scale as the global GEBCO UDIMs
TILE = 512           # median of ~60 scenes: 1024^2 tiles exceed EE user memory at 125 m


def composite(aoi, a):
    m0, m1 = a.months
    s2 = (ee.ImageCollection(S2_SR).filterBounds(aoi).filterDate(a.start, a.end)
          .filter(ee.Filter.calendarRange(m0, m1, "month"))
          .filter(ee.Filter.lt("CLOUDY_PIXEL_PERCENTAGE", a.max_cloud))
          .linkCollection(ee.ImageCollection(CSPLUS), ["cs_cdf"]))
    s2 = s2.map(lambda i: i.select(["B4", "B3", "B2"]).updateMask(i.select("cs_cdf").gte(a.cs)))
    rgb = s2.median().divide(10000.0).rename(["R", "G", "B"])
    n = s2.select("B4").count().rename("n").toFloat()
    # resample per tile before mosaic (a mosaic's default projection is 1 degree)
    dem = ee.ImageCollection(DEM).select("DEM").map(lambda i: i.resample("bilinear")).mosaic().rename("elev")
    return rgb.addBands(n).addBands(dem)


def sample_global(pattern, g, w, h):
    """Global linear colour UDIMs (8 x 4, earth_global.py) resampled to a w x h grid over patch g
    (nearest texel of a coarse mip level). None if the set is missing."""
    import OpenImageIO as oiio
    lon = g["lon_min"] + (np.arange(w) + 0.5) / w * (g["lon_max"] - g["lon_min"])
    lat = g["lat_max"] - (np.arange(h) + 0.5) / h * (g["lat_max"] - g["lat_min"])
    LON, LAT = np.meshgrid(lon, lat)
    u, v = (LON + 180) / 45.0, (LAT + 90) / 45.0
    col, row = np.floor(u).astype(int), np.floor(v).astype(int)
    out = np.zeros((h, w, 3), np.float32)
    for c, r in set(zip(col.ravel().tolist(), row.ravel().tolist())):
        path = pattern.replace("<UDIM>", str(1001 + c + 10 * r))
        inp = oiio.ImageInput.open(path)
        if not inp:
            return None
        mip = 0
        while inp.seek_subimage(0, mip + 1) and inp.spec().width >= 1024:
            mip += 1
        inp.seek_subimage(0, mip)
        img = inp.read_image(0, mip, 0, 3, oiio.FLOAT)
        inp.close()
        th, tw = img.shape[:2]
        m = (col == c) & (row == r)
        x = np.clip(((u[m] - c) * tw).astype(int), 0, tw - 1)
        y = np.clip(((1 - (v[m] - r)) * th).astype(int), 0, th - 1)
        out[m] = img[y, x]
    return out


def match_gain(rgb, valid, elev, g, pattern, f=16):
    """Per-channel gain so the S2 median matches the global map over land with S2 data
    (medians at ~1/f resolution)."""
    H, W = valid.shape
    hs, ws = H // f, W // f
    def down(x):
        return x[:hs * f, :ws * f].reshape(hs, f, ws, f, *x.shape[2:]).mean((1, 3))
    glob_rgb = sample_global(pattern, g, ws, hs)
    if glob_rgb is None:
        return [1.0, 1.0, 1.0], "global map missing"
    m = (down(valid.astype(np.float32)) > 0.999) & (down(elev) > 20.0)
    if m.sum() < 500:
        return [1.0, 1.0, 1.0], "too little land with data"
    s = down(rgb)[m]
    gl = glob_rgb[m]
    gain = [float(np.median(gl[:, i]) / max(np.median(s[:, i]), 1e-4)) for i in range(3)]
    if not all(0.33 < x < 3.0 for x in gain):
        return [1.0, 1.0, 1.0], f"match rejected (gain {[round(x, 2) for x in gain]}: season/snow mismatch with the global map?)"
    return gain, f"median match over {int(m.sum())} land samples"


def land_weight(elev_m, res_m, coast_km, f=4):
    """1 on land and within coast_km of it, smooth falloff to 0 over open water (where S2 water
    reads brighter than the global map's ocean and shows the patch square). At 1/f resolution."""
    H, W = elev_m.shape
    hs, ws = H // f, W // f
    land = (elev_m[:hs * f, :ws * f].reshape(hs, f, ws, f).max((1, 3)) > 0.5).astype(np.float32)
    r = max(1.0, coast_km * 1000.0 / (res_m * f))
    near = (box_blur(land, r) > 0.001).astype(np.float32)          # dilate by coast_km
    w = smoothstep(0.0, 1.0, box_blur(box_blur(near, r / 2), r / 2))
    return np.clip(resize(w, W, H), 0, 1).astype(np.float32)


def to_srgb(x):
    x = np.clip(x, 0, 1)
    return np.where(x <= 0.0031308, x * 12.92, 1.055 * x ** (1 / 2.4) - 0.055).astype(np.float32)


def default_out():
    d = os.environ.get("HIP_CACHE")
    return os.path.join(d, "textures", "earth", "ground") if d else None


def default_global():
    d = os.environ.get("HIP_CACHE")
    return os.path.join(d, "textures", "earth", "global", "earth_bmng_200407_lin_srgb.<UDIM>.exr") if d else ""


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--project", default=os.environ.get("EE_PROJECT"))
    p.add_argument("--name", required=True, help="file stem ground_<name>_* (use the clouds name)")
    p.add_argument("--lat", type=float, required=True)
    p.add_argument("--lon", type=float, required=True)
    p.add_argument("--size-km", type=float, default=150.0)
    p.add_argument("--res", type=float, default=20.0)
    p.add_argument("--context-km", type=float, default=0.0, help="also build a context patch this wide (0 = off)")
    p.add_argument("--context-res", type=float, default=125.0)
    p.add_argument("--start", default="2023-01-01", help="composite date range start (YYYY-MM-DD)")
    p.add_argument("--end", default="2025-01-01", help="composite date range end, exclusive")
    p.add_argument("--months", default="6-9", help="calendar months in the composite, e.g. 6-9 (summer, least snow)")
    p.add_argument("--max-cloud", type=float, default=60.0, help="skip scenes above this CLOUDY_PIXEL_PERCENTAGE")
    p.add_argument("--cs", type=float, default=0.6, help="Cloud Score+ cs_cdf threshold (higher = stricter)")
    p.add_argument("--feather", type=float, default=0.08, help="hero edge feather, fraction of the patch")
    p.add_argument("--context-feather", type=float, default=0.05, help="context edge feather, fraction")
    p.add_argument("--data-feather-km", type=float, default=3.0, help="blend width at the edge of S2 data (open ocean)")
    p.add_argument("--coast-km", type=float, default=3.0, help="S2 colour on land + this far offshore; open ocean keeps the global map")
    p.add_argument("--match", type=int, default=1, help="1: match colour to the global map (gain per channel)")
    p.add_argument("--global-map", default=default_global(), help="global colour UDIM pattern for --match")
    p.add_argument("--out", default=default_out())
    p.add_argument("--workers", type=int, default=12)
    p.add_argument("--skip-existing", type=int, default=0, help="1: exit if <stem>.json matches the request; reprocess if only processing parms differ")
    p.add_argument("--reprocess", action="store_true", help="rebuild outputs from the raw caches, no download")
    a = p.parse_args()
    a.months = tuple(int(x) for x in a.months.split("-"))
    return a


def main():
    load_dotenv()
    a = parse_args()
    if not a.out:
        sys.exit("need --out (HIP_CACHE not found)")
    os.makedirs(a.out, exist_ok=True)
    base = os.path.join(a.out, f"ground_{a.name}")
    request = {k: getattr(a, k) for k in ("lat", "lon", "size_km", "res", "context_km", "context_res",
                                          "start", "end", "max_cloud", "cs")}
    request["months"] = list(a.months)
    process = {k: getattr(a, k) for k in ("feather", "context_feather", "data_feather_km", "coast_km", "match")}
    process["global_map"] = os.path.normcase(os.path.normpath(a.global_map)) if a.match else ""
    old = None
    try:
        with open(base + ".json") as f:
            old = json.load(f)
    except (OSError, ValueError):
        pass
    have_raw = os.path.isfile(base + "_bands_Raw.exr") and (a.context_km <= 0 or os.path.isfile(base + "_context_bands_Raw.exr"))
    if a.skip_existing and old and old.get("request") == request and have_raw:
        if old.get("process") == process:
            print(f"ground_{a.name}: up to date, skipping")
            return
        print(f"ground_{a.name}: same download, new processing parms -> reprocess")
        a.reprocess = True
    if a.reprocess:
        if not have_raw:
            sys.exit("--reprocess needs an earlier full run (raw band EXRs)")
        return build(a, request, process, base)

    if not a.project:
        sys.exit("need --project (or env EE_PROJECT)")
    ee_init(a.project)
    patches = [("", make_grid(a.lat, a.lon, a.size_km, a.res))]
    if a.context_km > 0:
        patches.append(("_context", make_grid(a.lat, a.lon, a.context_km, a.context_res)))
    for suffix, g in patches:
        print(f"ground{suffix or ' hero'}: {g['width']}x{g['height']} px, S2 {a.start}..{a.end} months {a.months}", flush=True)
        t0 = time.time()
        bands = download(composite(aoi_of(g), a), g, a.workers, a.project, bands=RAW_BANDS, tile=TILE)
        print(f"  {time.time() - t0:.0f}s")
        meta = {k: g[k] for k in ("lon_min", "lon_max", "lat_min", "lat_max")}
        write_exr(base + suffix + "_bands_Raw.exr", bands, RAW_BANDS, meta, half=False)
        del bands
    build(a, request, process, base)


def build(a, request, process, base):
    patches = [("", make_grid(a.lat, a.lon, a.size_km, a.res), a.feather, a.res)]
    if a.context_km > 0:
        patches.append(("_context", make_grid(a.lat, a.lon, a.context_km, a.context_res), a.context_feather, a.context_res))
    # gain from the widest patch
    gs, gg = patches[-1][0], patches[-1][1]
    gain, gain_info = [1.0, 1.0, 1.0], "off"
    if a.match:
        b = read_exr(base + gs + "_bands_Raw.exr", RAW_BANDS)
        gain, gain_info = match_gain(b[..., :3], b[..., 3] > 0, b[..., 4], gg, a.global_map)
        del b
    print(f"colour gain {['%.3f' % x for x in gain]} ({gain_info})")
    mtlx, info, previews = {}, {}, []
    for suffix, g, feather, res in patches:
        b = read_exr(base + suffix + "_bands_Raw.exr", RAW_BANDS)
        H, W = b.shape[:2]
        rgb = np.nan_to_num(b[..., :3]) * np.array(gain, np.float32)
        valid = (b[..., 3] > 0).astype(np.float32)
        land = land_weight(np.nan_to_num(b[..., 4]), res, a.coast_km)
        elev = np.maximum(np.nan_to_num(b[..., 4]), 0) / ELEV_MAX_M
        del b
        edge = edge_feather(H, W, feather)
        w_col = strip_weight(valid, res, a.data_feather_km, f=4) * land * edge
        meta = {k: g[k] for k in ("lon_min", "lon_max", "lat_min", "lat_max")}
        u = write_udim(base + suffix + "_lin_srgb", np.concatenate([rgb, w_col[..., None]], -1),
                       ["R", "G", "B", "A"], meta, workers=a.workers)
        write_udim(base + suffix + "_elev_Raw", np.stack([elev, edge], -1), ["R", "G"], meta, workers=a.workers)
        p = udim_place2d(g, u)
        key = "context" if suffix else "hero"
        mtlx[f"{key}_offset"], mtlx[f"{key}_scale"] = p["offset"], p["scale"]
        info[key] = dict(width=W, height=H, res_m=res, bounds=meta, earth_uv=earth_uv(g), udim=u,
                         s2_fraction=float(valid.mean()))
        s = max(1, W // 1536)
        previews.append(to_srgb(rgb[::s, ::s] * w_col[::s, ::s, None]))
        print(f"ground{suffix or ' hero'}: {u['n']}x{u['n']} UDIM tiles of {u['tile_px']} px, S2 covers {valid.mean():.0%}")
        del rgb, valid, land, elev, edge, w_col
    h = min(x.shape[0] for x in previews)
    write_jpg(base + "_preview.jpg", np.concatenate([x[:h, :h] for x in previews], 1), 3072)
    side = dict(request=request, process=process, source=[S2_SR, CSPLUS, DEM], gain=gain, gain_info=gain_info,
                center=dict(lat=a.lat, lon=a.lon), elev_max_m=ELEV_MAX_M, mtlx=mtlx, **info,
                channels={"_lin_srgb": "RGB linear colour (S2 median x gain), A weight",
                          "_elev_Raw": "R elevation 0..1 = 0..6400 m (land), G weight"})
    with open(base + ".json", "w") as f:
        json.dump(side, f, indent=2)
    print("wrote", "\n  ".join([""] + sorted(set(glob.glob(base + "*")))))


if __name__ == "__main__":
    main()
