"""Fetch a high-res cloud patch from Sentinel-2 via Google Earth Engine.

Picks the most "interesting" cloudy pass (sharp cloud edges x a real mix of clear sky and solid
cloud, so thin haze loses) over a square around lat/lon in a date range, downloads it at 10-20 m
and writes EXRs + previews + JSON sidecar. Optionally adds a wide context patch for wide shots:
the same Sentinel-2 pass (whole strip, ~290 km swath) at --context-res, blended over same-day
MODIS Terra 250 m where the strip has no data.

Run with the project venv $HIP/.venv (gitignored; no global installs). From $HIP:

  # create once
  py -3.13 -m venv .venv
  .venv/Scripts/python.exe -m pip install -r scripts/requirements.txt
  # one-time auth (opens a browser)
  .venv/Scripts/python.exe -c "import ee; ee.Authenticate()"

  # list candidate passes (with thumbnail URLs) without downloading
  .venv/Scripts/python.exe scripts/ee_clouds.py --lat 58.5 --lon -150 --size-km 40 --start 2024-05-01 --end 2024-10-01 --list
  # download the best one (or --rank N, or --date YYYY-MM-DD) + 1600 km context
  .venv/Scripts/python.exe scripts/ee_clouds.py --lat 58.5 --lon -150 --size-km 40 --start 2024-05-01 --end 2024-10-01 --name gulf_of_alaska --context-km 1600
  # re-run only the local processing (levels, feathers) from the cached raw bands, no download
  .venv/Scripts/python.exe scripts/ee_clouds.py --lat 58.5 --lon -150 ... --name gulf_of_alaska --reprocess

EE_PROJECT (Google Cloud project registered for Earth Engine) and HIP_CACHE come from the
environment or scripts/.env. The TOP node /tasks/top/fetch_clouds in planets.hip runs this.

Data: COPERNICUS/S2_HARMONIZED (L1C TOA: B2/B3/B4 10 m, B11 20 m, B10 cirrus 60 m)
+ GOOGLE/CLOUD_SCORE_PLUS/V1/S2_HARMONIZED (cloud probability = 1 - cs, 10 m).
All granules of one pass are mosaicked (seconds apart, so no seams).
Context: all granules of the same S2 datatake over the context square, plus MODIS/061/MOD09GQ red
250 m + MOD09GA green/SWIR 500 m on the same UTC day (Terra ~10:30 local like S2) outside the strip.
B10 (1.375 um) sits in a water-vapour absorption band, so only high (ice) clouds show in it: that is
the high-cloud layer. Low clouds = B4 brightness x Cloud Score+ cloud mask.

Outputs in --out (default $HIP_CACHE/textures/earth/clouds); stem = clouds_<name> with --name
(fixed, overwritten on re-run), else clouds_<lat/lon>_<yyyymmdd>:
  <stem>_Raw.<UDIM>.exr        R low clouds, G high clouds (cirrus), B cloud probability,
                               A hero weight (1 inside, feathered to 0 at the patch edge)
  <stem>_context_Raw.<UDIM>.exr (--context-km) R low clouds, G high clouds (S2 strip only),
                               B S2 weight (1 = Sentinel-2 strip, 0 = MODIS)
  <stem>_preview.jpg           true colour | low | high (hero)
  <stem>_context_preview.jpg   low | high | S2 weight (context)
  <stem>.json                  date, lat/lon, Earth-UV placement (hero and context), scenes, stats, levels
  raw caches for --reprocess:  <stem>_bands_Raw.exr (hero TOA B2,B3,B4,B10,B11,cloud),
                               <stem>_strip_bands_Raw.exr (B4,B10,cloud,valid), <stem>_modis_bands_Raw.exr
Projection: EPSG:4326 (row 0 = north), x spacing scaled by cos(lat) so pixels are ~square on the ground.
Maps onto equirect Earth UVs u = (lon + 180) / 360, v = (lat + 90) / 180; the JSON "mtlx" block holds
MaterialX place2d values (operationorder TRS: uv' = (uv - offset) / scale) for each texture.
Textures fed to Houdini are UDIM sets (n x n tiles <= 4096 px, tiled + mip-mapped, file name with <UDIM>):
the place2d scale maps the patch onto tiles 1001..; outside the tiles Karma returns the image default (0).
"""

import argparse
import datetime as dt
import json
import math
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed

import numpy as np

import ee

S2 = "COPERNICUS/S2_HARMONIZED"
CSPLUS = "GOOGLE/CLOUD_SCORE_PLUS/V1/S2_HARMONIZED"
BANDS = ["B2", "B3", "B4", "B10", "B11", "cloud"]
STRIP_BANDS = ["B4", "B10", "cloud", "valid"]
MODIS_BANDS = ["red", "green", "swir"]
TILE = 1024  # 1024^2 * 6 bands * float32 = 25 MB < 48 MB computePixels limit
MOD_GQ = "MODIS/061/MOD09GQ"
MOD_GA = "MODIS/061/MOD09GA"
HV_URL = "https://earthengine-highvolume.googleapis.com"
DEADLINE_MS = 60000


# ---------------------------------------------------------------- geometry

def make_grid(lat, lon, size_km, res_m):
    """Square-on-the-ground patch in EPSG:4326."""
    n = int(round(size_km * 1000.0 / res_m))
    half_lat = size_km / 2.0 / 110.574
    half_lon = size_km / 2.0 / (111.320 * math.cos(math.radians(lat)))
    g = dict(
        width=n, height=n,
        lon_min=lon - half_lon, lon_max=lon + half_lon,
        lat_min=lat - half_lat, lat_max=lat + half_lat,
    )
    g["sx"] = (g["lon_max"] - g["lon_min"]) / n
    g["sy"] = (g["lat_max"] - g["lat_min"]) / n
    return g


def earth_uv(g):
    """Patch bounds in the Earth sphere's equirect UVs (u = (lon + 180) / 360, v = (lat + 90) / 180)."""
    return dict(u_min=(g["lon_min"] + 180) / 360, u_max=(g["lon_max"] + 180) / 360,
                v_min=(g["lat_min"] + 90) / 180, v_max=(g["lat_max"] + 90) / 180)


def place2d(g):
    """MaterialX place2d (TRS, pivot 0) values that map Earth UVs onto this patch's 0..1."""
    e = earth_uv(g)
    return dict(offset=[e["u_min"], e["v_min"]], scale=[e["u_max"] - e["u_min"], e["v_max"] - e["v_min"]])


def aoi_of(g):
    return ee.Geometry.Rectangle([g["lon_min"], g["lat_min"], g["lon_max"], g["lat_max"]],
                                 proj="EPSG:4326", geodesic=False)


# ---------------------------------------------------------------- EE side

def find_passes(aoi, start, end):
    """Granule ids grouped by pass. Id = <datatake start>_<product time>_<MGRS tile>,
    so granules sharing the first 15 chars come from one pass (seconds apart, seamless mosaic)."""
    ids = (ee.ImageCollection(CSPLUS).filterBounds(aoi).filterDate(start, end)
           .aggregate_array("system:index").getInfo())
    passes = {}
    for i in ids:
        t = i[:15]  # 20240712T212531
        passes.setdefault(f"{t[:4]}-{t[4:6]}-{t[6:8]}T{t[9:]}", []).append(i)
    return passes


def pass_mosaic(ids):
    """TOA reflectance + cloud probability, bicubic so B10/B11 upsample smoothly.
    Resample per granule BEFORE mosaic: a mosaic's default projection is 1 degree,
    so resampling the mosaic interpolates at 1 degree and blurs everything away."""
    s2 = ee.ImageCollection([ee.Image(f"{S2}/{i}").select(["B2", "B3", "B4", "B10", "B11"])
                             .resample("bicubic") for i in ids])
    cs = ee.ImageCollection([ee.Image(f"{CSPLUS}/{i}").select("cs").resample("bicubic") for i in ids])
    refl = s2.mosaic().toFloat().divide(10000.0)
    cloud = ee.Image(1).subtract(cs.mosaic()).rename("cloud")
    return refl.addBands(cloud)


def strip_mosaic(ids):
    """B4, B10, cloud + valid (1 where both S2 and Cloud Score+ have data) for the context strip."""
    m = pass_mosaic(ids)
    valid = m.select("B4").mask().multiply(m.select("cloud").mask()).rename("valid").toFloat()
    return m.select(["B4", "B10", "cloud"]).addBands(valid)


def score_passes(passes, aoi, stat_scale, grad_scale, batch=10, workers=6):
    """Per pass, from Cloud Score+ only (c = cloud probability):
      cov            fraction of the patch with data
      cloud_mean     mean c
      clear, cloudy  fractions with c < 0.3 / c > 0.7 (thin haze sits at ~0.5 and counts as neither)
      grad           mean |grad c| per pixel at grad_scale: sharp cloud edges high, smooth haze low
    Small batches stay under EE memory limits."""
    zero = ee.Image(0).rename("cov")
    fine = ee.Projection("EPSG:3857").atScale(grad_scale)

    def stats(key):
        cs = ee.ImageCollection([ee.Image(f"{CSPLUS}/{i}") for i in passes[key]]).select("cs").mosaic()
        c = ee.Image(1).subtract(cs).rename("cloud")
        cov = zero.where(cs.mask().gt(0), 1)
        coarse = c.addBands(c.lt(0.3).rename("clear")).addBands(c.gt(0.7).rename("cloudy")).addBands(cov)
        grad = (c.reproject(fine).gradient().pow(2).reduce(ee.Reducer.sum()).sqrt()
                .multiply(grad_scale).rename("grad"))
        r = (coarse.reduceRegion(ee.Reducer.mean(), aoi, stat_scale, maxPixels=1e9, tileScale=2)
             .combine(grad.reduceRegion(ee.Reducer.mean(), aoi, grad_scale, maxPixels=1e9, tileScale=4)))
        return ee.Feature(None, r.set("key", key))

    def run(chunk):
        for attempt in range(5):
            try:
                fc = ee.FeatureCollection([stats(k) for k in chunk])
                return [f["properties"] for f in fc.getInfo()["features"]]
            except Exception:
                if attempt == 4:
                    raise
                time.sleep(2 ** attempt)

    keys = sorted(passes)
    chunks = [keys[i:i + batch] for i in range(0, len(keys), batch)]
    out = []
    with ThreadPoolExecutor(workers) as pool:
        for res in pool.map(run, chunks):
            out += res
            print(f"  scored {len(out)}/{len(keys)} passes", end="\r", flush=True)
    print()
    for s in out:
        s["cloud_mean"] = s.pop("cloud", None)
        s["cov"] = s.get("cov") or 0.0
        s["ids"] = passes[s["key"]]
    return out


def thumb_url(ids, aoi):
    vis = pass_mosaic(ids).visualize(bands=["B4", "B3", "B2"], min=0, max=0.6, gamma=1.4)
    # patch is square on the ground, not in degrees: force a square thumbnail
    return vis.getThumbURL({"region": aoi, "dimensions": "512x512", "format": "png"})


# ---------------------------------------------------------------- download

def ee_init(project):
    """High-volume endpoint is meant for many computePixels calls. The deadline matters:
    without it a stalled request hangs forever (seen: 10+ min on a 7 s tile)."""
    ee.Initialize(project=project, opt_url=HV_URL)
    ee.data.setDeadline(DEADLINE_MS)


_worker_expr = {}


def _worker_init(project):
    ee_init(project)


def _worker_fetch(expr_json, bands, g, x0, y0, w, h):
    # the ee client is not thread-safe (threads hang), so tiles run in processes;
    # expressions cross the process boundary serialized
    if expr_json not in _worker_expr:
        _worker_expr.clear()
        _worker_expr[expr_json] = ee.deserializer.fromJSON(expr_json)
    return fetch_tile(_worker_expr[expr_json], g, x0, y0, w, h, bands=bands)


def fetch_tile(expr, g, x0, y0, w, h, retries=6, bands=BANDS):
    req = {
        "expression": expr,
        "fileFormat": "NUMPY_NDARRAY",
        "grid": {
            "dimensions": {"width": w, "height": h},
            "affineTransform": {
                "scaleX": g["sx"], "shearX": 0, "translateX": g["lon_min"] + x0 * g["sx"],
                "shearY": 0, "scaleY": -g["sy"], "translateY": g["lat_max"] - y0 * g["sy"],
            },
            "crsCode": "EPSG:4326",
        },
    }
    for attempt in range(retries):
        try:
            a = ee.data.computePixels(req)
            return x0, y0, np.stack([a[b] for b in bands], axis=-1).astype(np.float32)
        except Exception as e:  # quota / transient errors
            if attempt == retries - 1:
                raise
            wait = 2 ** attempt
            print(f"  tile {x0},{y0} failed ({e}); retry in {wait}s", flush=True)
            time.sleep(wait)


def download(img, g, workers, project, bands=BANDS, tile=TILE):
    expr_json = img.select(bands).unmask(0, False).toFloat().serialize()  # sameFootprint=False: MODIS sinusoidal → -inf otherwise
    W, H = g["width"], g["height"]
    out = np.zeros((H, W, len(bands)), np.float32)
    jobs = [(x, y, min(tile, W - x), min(tile, H - y)) for y in range(0, H, tile) for x in range(0, W, tile)]
    done = 0
    with ProcessPoolExecutor(min(workers, len(jobs)), initializer=_worker_init, initargs=(project,)) as pool:
        futs = [pool.submit(_worker_fetch, expr_json, bands, g, *j) for j in jobs]
        for f in as_completed(futs):
            x0, y0, a = f.result()
            out[y0:y0 + a.shape[0], x0:x0 + a.shape[1]] = a
            done += 1
            print(f"  tiles {done}/{len(jobs)}", end="\r", flush=True)
    print()
    return out


def modis_context(day):
    """Terra MODIS for one UTC day: red/NIR at 250 m (MOD09GQ) + green/SWIR at 500 m (MOD09GA).
    Terra crosses at ~10:30 local like Sentinel-2, so the clouds match the hero pass."""
    d0 = ee.Date(day)
    gq = ee.ImageCollection(MOD_GQ).filterDate(d0, d0.advance(1, "day")).first()
    ga = ee.ImageCollection(MOD_GA).filterDate(d0, d0.advance(1, "day")).first()
    red = ee.Image(gq).select("sur_refl_b01").rename("red")
    grn = ee.Image(ga).select("sur_refl_b04").rename("green")
    swir = ee.Image(ga).select("sur_refl_b06").rename("swir")
    return red.addBands(grn).addBands(swir).toFloat().divide(10000.0).resample("bilinear")


def datatake_ids(aoi, day, key):
    """All granules of the pass `key` (YYYY-MM-DDTHHMMSS) that touch aoi."""
    d0 = dt.date.fromisoformat(day)
    return find_passes(aoi, str(d0), str(d0 + dt.timedelta(days=1))).get(key, [])


# ---------------------------------------------------------------- local processing

def smoothstep(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3 - 2 * t)


def box_blur(a, r):
    """Separable box blur, radius r px, edges clamped."""
    r = int(round(r))
    if r < 1:
        return a.astype(np.float32)
    for ax in (0, 1):
        pad = [(0, 0), (0, 0)]
        pad[ax] = (r + 1, r)
        c = np.cumsum(np.pad(a, pad, mode="edge"), axis=ax, dtype=np.float64)
        n = a.shape[ax]
        a = (np.take(c, np.arange(2 * r + 1, 2 * r + 1 + n), axis=ax) - np.take(c, np.arange(n), axis=ax)) / (2 * r + 1)
    return a.astype(np.float32)


def resize(a, w, h):
    """Resize HxW or HxWxC float array with OIIO (triangle filter = bilinear-like)."""
    import OpenImageIO as oiio
    from OpenImageIO import ImageBuf, ImageBufAlgo, ROI
    a3 = a[..., None] if a.ndim == 2 else a
    c = a3.shape[2]
    out = ImageBufAlgo.resize(ImageBuf(np.ascontiguousarray(a3, np.float32)), filtername="triangle",
                              roi=ROI(0, w, 0, h, 0, 1, 0, c))
    r = out.get_pixels(oiio.FLOAT).reshape(h, w, c)
    return r[..., 0] if a.ndim == 2 else r


def edge_feather(h, w, feather):
    """1 inside, smoothstep to 0 over `feather` (fraction of the patch) at each edge."""
    y = (np.arange(h, dtype=np.float32) + 0.5) / h
    x = (np.arange(w, dtype=np.float32) + 0.5) / w
    ey = np.minimum(y, 1 - y)[:, None]
    ex = np.minimum(x, 1 - x)[None, :]
    return smoothstep(0.0, feather, np.minimum(ex, ey)).astype(np.float32)


def strip_weight(valid, res_m, feather_km, f=8):
    """Weight of the S2 strip: 1 inside, ramps to 0 over feather_km before the data edge.
    Computed at 1/f resolution (cheap) and upsampled."""
    H, W = valid.shape
    hs, ws = H // f, W // f
    v = valid[:hs * f, :ws * f].reshape(hs, f, ws, f).mean((1, 3))
    r = max(1.0, feather_km * 1000.0 / (res_m * f))
    inner = (box_blur((v > 0.999).astype(np.float32), r) > 0.999).astype(np.float32)  # erode by r
    w = smoothstep(0.0, 1.0, box_blur(box_blur(inner, r / 2), r / 2))
    return (resize(w, W, H) * (valid > 0.5)).astype(np.float32)


def quantile_match(src, ref, mask, n=2_000_000, seed=0):
    """Remap src so its value distribution matches ref where mask is set."""
    idx = np.flatnonzero(mask.ravel())
    if len(idx) < 10000:
        return src, False
    rng = np.random.default_rng(seed)
    pick = rng.choice(idx, min(n, len(idx)), replace=False)
    q = np.linspace(0, 1, 513)
    sq = np.quantile(src.ravel()[pick], q) + np.arange(len(q)) * 1e-7  # strictly increasing
    rq = np.quantile(ref.ravel()[pick], q)
    return np.interp(src, sq, rq).astype(np.float32), True


def cloud_raw(b4, b10, cloud, cloud_lo, cloud_hi):
    """Raw TOA reflectance of low clouds (B4 x Cloud Score+ mask, which removes the ground) and
    of high clouds (B10 cirrus: water vapour hides everything below)."""
    return b4 * smoothstep(cloud_lo, cloud_hi, cloud), b10


def full_range_white(*arrays):
    """Largest finite value over all arrays: maps the whole input range to 0..1, nothing clipped."""
    return max(float(np.nanmax(x)) if x.size else 0.0 for x in arrays) or 1.0


def make_context(s_low_raw, s_high_raw, valid, modis, levels, a, res_m):
    """Context RGB = low, high, S2 weight. The S2 strip uses the same white points as the hero;
    MODIS red (snow removed by NDSI) is quantile-matched to the S2 low clouds where both exist."""
    H, W = valid.shape
    s2_low = s_low_raw / levels["low_B4_white"]
    s2_high = s_high_raw / levels["high_B10_white"]
    m = resize(np.nan_to_num(modis), W, H)
    red, grn, swir = m[..., 0], m[..., 1], m[..., 2]
    ndsi = (grn - swir) / np.maximum(grn + swir, 1e-4)
    modis_low = (np.maximum(red, 0) * (1 - smoothstep(0.35, 0.55, ndsi))).astype(np.float32)
    del m, red, grn, swir, ndsi
    modis_low, matched = quantile_match(modis_low, s2_low, valid > 0.999)
    if not matched:
        modis_low = modis_low / full_range_white(modis_low)
    w = strip_weight(valid, res_m, a.strip_feather_km)
    low = modis_low + (s2_low - modis_low) * w
    high = s2_high * w
    info = dict(s2_fraction=float((valid > 0.5).mean()), modis_matched=matched)
    return np.stack([low, high, w], -1).astype(np.float32), info


# ---------------------------------------------------------------- files

def write_exr(path, arr, channels, meta, half=True, mip=False, compression="zips"):
    """mip=True: tiled + mip-mapped (maketx-style), so renderers filter the fine texels when the
    patch is seen from hundreds of km instead of aliasing."""
    import OpenImageIO as oiio
    h, w, c = arr.shape
    spec = oiio.ImageSpec(w, h, c, "half" if half else "float")
    spec.channelnames = tuple(channels)
    spec.attribute("compression", compression)
    for k, v in meta.items():
        spec.attribute(f"ee:{k}", v)
    if mip:
        buf = oiio.ImageBuf(spec)
        buf.set_pixels(oiio.ROI(0, w, 0, h, 0, 1, 0, c), np.ascontiguousarray(arr, np.float32))
        cfg = oiio.ImageSpec()
        cfg.attribute("tile_width", 64)
        cfg.attribute("tile_height", 64)
        cfg.attribute("compression", compression)
        cfg.attribute("maketx:filtername", "lanczos3")
        cfg.set_format(oiio.HALF if half else oiio.FLOAT)
        if not oiio.ImageBufAlgo.make_texture(oiio.MakeTxTexture, buf, path, cfg):
            raise RuntimeError(f"cannot write {path}: {oiio.geterror()}")
        return
    out = oiio.ImageOutput.create(path)
    if not out or not out.open(path, spec):
        raise RuntimeError(f"cannot write {path}: {oiio.geterror()}")
    out.write_image(arr)
    out.close()


UDIM_MAX_TILE = 4096


def udim_path(base, tile):
    return f"{base}.{tile}.exr"


def write_udim(base, arr, channels, meta, half=True, max_tile=UDIM_MAX_TILE, workers=4, compression="zips"):
    """Split a north-up HxWxC patch into n x n UDIM tiles <base>.<1001..>.exr (tiled + mip-mapped),
    n = smallest power of 2 with tiles <= max_tile px. Tile size T = ceil(W / n); the last column/row is
    zero-padded, so the patch's 0..1 spans W / T UDIM units: place2d scale x T / W (see udim_place2d).
    Row 0 (north) lands in the top tile row (UDIM v = n - 1). Stale tiles of the same base are removed.
    Returns dict(n, tile_px, fx, fy) with fx = T / W, fy = T / H."""
    import glob
    h, w, c = arr.shape
    n = 1
    while math.ceil(max(w, h) / n) > max_tile:
        n *= 2
    T = math.ceil(max(w, h) / n)
    for f in glob.glob(glob.escape(base) + ".1[0-9][0-9][0-9].exr"):
        os.remove(f)
    jobs = []
    for j in range(n):          # UDIM row (v), 0 = south
        for i in range(n):      # UDIM column (u)
            y0, x0 = (n - 1 - j) * T, i * T
            tile = np.zeros((T, T, c), np.float32)
            part = arr[y0:y0 + T, x0:x0 + T]
            if part.size == 0:
                continue
            tile[:part.shape[0], :part.shape[1]] = part
            jobs.append((udim_path(base, 1001 + i + 10 * j), tile))
    with ThreadPoolExecutor(min(workers, len(jobs))) as pool:
        list(pool.map(lambda jb: write_exr(jb[0], jb[1], channels, meta, half=half, mip=True,
                                           compression=compression), jobs))
    return dict(n=n, tile_px=T, fx=T / w, fy=T / h)


def udim_place2d(g, u):
    """place2d for a UDIM patch: the patch's 0..1 becomes 0..W/T UDIM units."""
    p = place2d(g)
    return dict(offset=p["offset"], scale=[p["scale"][0] * u["fx"], p["scale"][1] * u["fy"]])


def read_exr(path, channels):
    """Channels by name (EXR stores them sorted, not in write order)."""
    import OpenImageIO as oiio
    inp = oiio.ImageInput.open(path)
    if not inp:
        raise RuntimeError(f"cannot read {path}: {oiio.geterror()}")
    names = list(inp.spec().channelnames)
    a = inp.read_image(0, 0, 0, len(names), oiio.FLOAT)
    inp.close()
    return np.ascontiguousarray(a[..., [names.index(c) for c in channels]])


def write_jpg(path, strip, max_w):
    import OpenImageIO as oiio
    from OpenImageIO import ImageBuf, ImageBufAlgo, ROI
    h, w = strip.shape[:2]
    s = min(1.0, max_w / w)
    small = ImageBufAlgo.resize(ImageBuf(np.ascontiguousarray(strip, np.float32)),
                                roi=ROI(0, max(1, int(w * s)), 0, max(1, int(h * s)), 0, 1, 0, 3))
    small.set_write_format(oiio.UINT8)
    if not small.write(path):
        raise RuntimeError(f"cannot write {path}: {small.geterror()}")


def write_preview(path, bands, clouds, max_px=1536):
    b = {n: bands[..., i] for i, n in enumerate(BANDS)}
    tc = np.clip(np.stack([b["B4"], b["B3"], b["B2"]], -1) / 0.6, 0, 1) ** (1 / 1.4)
    low = np.repeat(clouds[..., :1], 3, -1) ** (1 / 2.2)
    high = np.repeat(clouds[..., 1:2], 3, -1) ** (1 / 2.2)
    write_jpg(path, np.concatenate([tc, low, high], axis=1), max_px * 3)


def write_context_preview(path, ctx, max_px=1536):
    parts = [np.repeat(ctx[..., i:i + 1], 3, -1) ** (1 / 2.2) for i in range(3)]
    write_jpg(path, np.concatenate(parts, axis=1), max_px * 3)


# ---------------------------------------------------------------- main

def load_dotenv():
    """KEY=VALUE lines from .env next to this script; real env vars win."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.isfile(path):
        return
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def default_out():
    d = os.environ.get("HIP_CACHE")
    if not d:
        try:
            import hou
            d = hou.text.expandString("$HIP_CACHE")
            d = None if d.startswith("$") or not d else d
        except Exception:
            d = None
    return os.path.join(d, "textures", "earth", "clouds") if d else None


def parse_args():
    today = dt.date.today()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--project", default=os.environ.get("EE_PROJECT"), help="Google Cloud project registered for Earth Engine (default: EE_PROJECT from env or scripts/.env)")
    p.add_argument("--lat", type=float, required=True)
    p.add_argument("--lon", type=float, required=True)
    p.add_argument("--size-km", type=float, default=40.0, help="patch edge length (default 40 km)")
    p.add_argument("--res", type=float, default=10.0, help="metres per pixel (default 10)")
    p.add_argument("--start", default=str(today - dt.timedelta(days=365)), help="YYYY-MM-DD (default: a year ago)")
    p.add_argument("--end", default=str(today), help="YYYY-MM-DD, exclusive")
    p.add_argument("--date", help="force this day (YYYY-MM-DD); overrides --start/--end")
    p.add_argument("--rank", type=int, default=1, help="download the N-th best pass")
    p.add_argument("--list", action="store_true", help="only print ranked candidates + thumbnail URLs")
    p.add_argument("--top", type=int, default=10, help="candidates to print")
    p.add_argument("--min-cloud", type=float, default=0.25, help="min mean cloud fraction in the patch")
    p.add_argument("--max-cloud", type=float, default=0.85, help="max mean cloud fraction in the patch")
    p.add_argument("--min-coverage", type=float, default=0.98, help="min fraction of the patch with data")
    p.add_argument("--stat-scale", type=float, default=200.0, help="metres per pixel for cover/fraction stats")
    p.add_argument("--grad-scale", type=float, default=40.0, help="metres per pixel for the edge-sharpness stat")
    p.add_argument("--cloud-lo", type=float, default=0.35, help="cloud prob where the low-cloud mask starts")
    p.add_argument("--cloud-hi", type=float, default=0.65, help="cloud prob where the low-cloud mask is full")
    p.add_argument("--feather", type=float, default=0.08, help="hero alpha edge feather, fraction of the patch")
    p.add_argument("--name", help="file stem clouds_<name>_* (fixed name, overwritten on re-run); default clouds_<lat/lon>_<date>_*")
    p.add_argument("--context-km", type=float, default=0.0, help="also build a context patch this wide (0 = off)")
    p.add_argument("--context-res", type=float, default=125.0, help="context metres per pixel (S2 strip; default 125 = 2x MODIS)")
    p.add_argument("--modis-res", type=float, default=250.0, help="MODIS download metres per pixel (native 250), upsampled to --context-res")
    p.add_argument("--strip-feather-km", type=float, default=20.0, help="S2 strip to MODIS blend width at the swath edge")
    p.add_argument("--out", default=default_out(), help="output dir (default $HIP_CACHE/textures/earth/clouds)")
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--skip-existing", type=int, default=0, help="1: exit if <stem>.json matches the request; if only processing parms differ, reprocess from the raw caches (for TOP caching)")
    p.add_argument("--reprocess", action="store_true", help="rebuild outputs from the cached raw bands (needs --name), no download")
    a = p.parse_args()
    a.date = a.date or None  # "" from the TOP node = no fixed date
    return a


def main():
    load_dotenv()
    a = parse_args()
    request = {k: getattr(a, k) for k in ("lat", "lon", "size_km", "res", "start", "end", "date", "rank",
                                          "context_km", "context_res", "modis_res")}
    process = {k: getattr(a, k) for k in ("cloud_lo", "cloud_hi", "feather", "strip_feather_km")}
    process["levels"] = "full range"
    process["output"] = "udim"  # older runs wrote single EXRs: reprocess them from the raw caches
    base = os.path.join(a.out, f"clouds_{a.name}") if (a.name and a.out) else None

    old = None
    if base:
        try:
            with open(base + ".json") as f:
                old = json.load(f)
        except (OSError, ValueError):
            pass
    have_raw = base and all(os.path.isfile(base + s) for s in
                            ["_bands_Raw.exr"] + (["_strip_bands_Raw.exr", "_modis_bands_Raw.exr"] if a.context_km > 0 else []))
    if a.skip_existing and old and old.get("request") == request:
        if old.get("process") == process:
            print(f"clouds_{a.name}: up to date, skipping (set --skip-existing 0 to refetch)")
            return
        if have_raw:
            print(f"clouds_{a.name}: same download, new processing parms -> reprocess")
            a.reprocess = True
    if a.reprocess:
        if not (old and have_raw):
            sys.exit("--reprocess needs --name and an earlier full run (json + raw band EXRs)")
        return build(a, request, process, base, reuse=old)

    if not a.project:
        sys.exit("need --project (or env EE_PROJECT): a Google Cloud project registered for Earth Engine")
    try:
        ee_init(a.project)
    except Exception as e:
        sys.exit(f"Earth Engine init failed: {e}\nAuthenticate once with:  {sys.executable} -c \"import ee; ee.Authenticate()\"")

    if a.date:
        d0 = dt.date.fromisoformat(a.date)
        a.start, a.end = str(d0), str(d0 + dt.timedelta(days=1))

    g = make_grid(a.lat, a.lon, a.size_km, a.res)
    aoi = aoi_of(g)
    print(f"patch {a.size_km} km @ {a.res} m = {g['width']}x{g['height']} px, "
          f"lon {g['lon_min']:.4f}..{g['lon_max']:.4f}, lat {g['lat_min']:.4f}..{g['lat_max']:.4f}, {a.start}..{a.end}")

    passes = find_passes(aoi, a.start, a.end)
    print(f"{sum(map(len, passes.values()))} Sentinel-2 granules in {len(passes)} passes; scoring ...", flush=True)
    if not passes:
        sys.exit("no imagery in range")
    t0 = time.time()
    stats = score_passes(passes, aoi, a.stat_scale, a.grad_scale)
    print(f"  {time.time() - t0:.0f}s")

    def ok(s):
        return (s.get("cov", 0) >= a.min_coverage and s.get("cloud_mean") is not None
                and s.get("grad") is not None and a.min_cloud <= s["cloud_mean"] <= a.max_cloud)

    good = [s for s in stats if ok(s)]
    gmax = max((s["grad"] for s in good), default=1.0) or 1.0
    for s in stats:
        # sharp structure x a real mix of clear and solid cloud; haze / overcast / clear score low
        s["balance"] = 4 * (s.get("clear") or 0) * (s.get("cloudy") or 0)
        s["score"] = math.sqrt(s["balance"]) * s["grad"] / gmax if ok(s) else -1.0
    stats.sort(key=lambda s: s["score"], reverse=True)
    good = [s for s in stats if s["score"] >= 0]
    print(f"{len(stats)} passes, {len(good)} pass the coverage/cloud filters\n")
    print(f"{'#':>3} {'pass (UTC)':18} {'score':>6} {'cloud':>6} {'clear':>6} {'solid':>6} {'grad':>6} {'cov':>5}")
    for i, s in enumerate(good[:a.top], 1):
        print(f"{i:>3} {s['key']:18} {s['score']:6.3f} {s['cloud_mean']:6.2f} {s['clear']:6.2f} "
              f"{s['cloudy']:6.2f} {s['grad']:6.3f} {s['cov']:5.2f}")
    if not good:
        sys.exit("\nnothing passed the filters; widen the dates or relax --min-cloud/--max-cloud/--min-coverage")

    if a.list:
        print("\nthumbnails (true colour):")
        for i, s in enumerate(good[:a.top], 1):
            print(f"{i:>3} {s['key']}: {thumb_url(s['ids'], aoi)}")
        return

    if not a.out:
        sys.exit("need --out (HIP_CACHE not found)")
    os.makedirs(a.out, exist_ok=True)
    pick = good[min(a.rank, len(good)) - 1]
    day = pick["key"][:10]
    if not base:
        ll = f"lat{a.lat:.2f}_lon{a.lon:.2f}".replace("-", "m").replace(".", "p")
        base = os.path.join(a.out, f"clouds_{ll}_{day.replace('-', '')}")

    print(f"\ndownloading {pick['key']} ...", flush=True)
    t0 = time.time()
    bands = download(pass_mosaic(pick["ids"]), g, a.workers, a.project)
    print(f"  {time.time() - t0:.0f}s")
    meta = dict(lon_min=g["lon_min"], lon_max=g["lon_max"], lat_min=g["lat_min"], lat_max=g["lat_max"],
                pass_key=pick["key"], crs="EPSG:4326")
    write_exr(base + "_bands_Raw.exr", bands, BANDS, meta)

    strip_ids = []
    if a.context_km > 0:
        cg = make_grid(a.lat, a.lon, a.context_km, a.context_res)
        mg = make_grid(a.lat, a.lon, a.context_km, a.modis_res)
        cmeta = dict(lon_min=cg["lon_min"], lon_max=cg["lon_max"], lat_min=cg["lat_min"], lat_max=cg["lat_max"],
                     day=day, crs="EPSG:4326")
        strip_ids = datatake_ids(aoi_of(cg), day, pick["key"])
        print(f"context: S2 strip ({len(strip_ids)} granules) {a.context_km} km @ {a.context_res} m = "
              f"{cg['width']}x{cg['height']} px", flush=True)
        t0 = time.time()
        strip = download(strip_mosaic(strip_ids), cg, a.workers, a.project, bands=STRIP_BANDS)
        print(f"  {time.time() - t0:.0f}s")
        write_exr(base + "_strip_bands_Raw.exr", strip, STRIP_BANDS, dict(cmeta, pass_key=pick["key"]))
        del strip
        print(f"context: MODIS Terra {day} @ {a.modis_res} m = {mg['width']}x{mg['height']} px", flush=True)
        t0 = time.time()
        modis = download(modis_context(day), mg, a.workers, a.project, bands=MODIS_BANDS)
        print(f"  {time.time() - t0:.0f}s")
        write_exr(base + "_modis_bands_Raw.exr", modis, MODIS_BANDS, cmeta, half=False)
        del modis

    sel = dict(pass_key=pick["key"], scenes=pick["ids"], strip_scenes=strip_ids, day=day,
               stats={k: pick[k] for k in ("score", "cloud_mean", "clear", "cloudy", "balance", "grad", "cov") if k in pick})
    build(a, request, process, base, sel=sel)


def build(a, request, process, base, sel=None, reuse=None):
    """Local processing from the raw band EXRs -> textures, previews, JSON."""
    if reuse:
        sel = {k: reuse.get(k) for k in ("pass_key", "scenes", "strip_scenes", "day", "stats")}
    g = make_grid(a.lat, a.lon, a.size_km, a.res)
    meta = dict(lon_min=g["lon_min"], lon_max=g["lon_max"], lat_min=g["lat_min"], lat_max=g["lat_max"],
                pass_key=sel["pass_key"], crs="EPSG:4326")
    bands = read_exr(base + "_bands_Raw.exr", BANDS)
    b = {n: np.nan_to_num(bands[..., i]) for i, n in enumerate(BANDS)}
    low_raw, high_raw = cloud_raw(b["B4"], b["B10"], b["cloud"], a.cloud_lo, a.cloud_hi)
    strip = None
    if a.context_km > 0:
        st = read_exr(base + "_strip_bands_Raw.exr", STRIP_BANDS)
        sb = {n: np.nan_to_num(st[..., i]) for i, n in enumerate(STRIP_BANDS)}
        del st
        s_low_raw, s_high_raw = cloud_raw(sb["B4"], sb["B10"], sb["cloud"], a.cloud_lo, a.cloud_hi)
        strip = (s_low_raw, s_high_raw, sb["valid"])
        inside = sb["valid"] > 0.5
        del sb
    # full range: white = largest value in hero + strip, black = 0; look is shaped in the material
    levels = dict(cloud_lo=a.cloud_lo, cloud_hi=a.cloud_hi, mode="full range (0 .. max of hero + strip)",
                  low_B4_white=full_range_white(low_raw, *( [strip[0][inside]] if strip else [])),
                  high_B10_white=full_range_white(high_raw, *( [strip[1][inside]] if strip else [])))
    clouds = np.stack([low_raw / levels["low_B4_white"], np.maximum(high_raw, 0) / levels["high_B10_white"],
                       b["cloud"]], -1).astype(np.float32)
    hero = np.concatenate([clouds, edge_feather(g["height"], g["width"], a.feather)[..., None]], -1)
    hero_udim = write_udim(base + "_Raw", hero, ["R", "G", "B", "A"], meta, workers=a.workers)
    write_preview(base + "_preview.jpg", bands, clouds)
    del bands, b, clouds, hero, low_raw, high_raw
    files = [f"_Raw.<UDIM>.exr ({hero_udim['n']}x{hero_udim['n']} tiles)", "_preview.jpg", "_bands_Raw.exr"]
    hp = udim_place2d(g, hero_udim)
    mtlx = {"hero_offset": hp["offset"], "hero_scale": hp["scale"]}

    context = None
    if a.context_km > 0:
        cg = make_grid(a.lat, a.lon, a.context_km, a.context_res)
        cmeta = dict(lon_min=cg["lon_min"], lon_max=cg["lon_max"], lat_min=cg["lat_min"], lat_max=cg["lat_max"],
                     day=sel["day"], crs="EPSG:4326")
        t0 = time.time()
        s_low_raw, s_high_raw, valid = strip
        s_high_raw = np.maximum(s_high_raw, 0)
        ctx, info = make_context(s_low_raw, s_high_raw, valid,
                                 read_exr(base + "_modis_bands_Raw.exr", MODIS_BANDS), levels, a, a.context_res)
        del strip, s_low_raw, s_high_raw, valid
        ctx_udim = write_udim(base + "_context_Raw", ctx, ["R", "G", "B"], cmeta, workers=a.workers)
        write_context_preview(base + "_context_preview.jpg", ctx)
        del ctx
        print(f"context built in {time.time() - t0:.0f}s, S2 covers {info['s2_fraction']:.0%}")
        files += [f"_context_Raw.<UDIM>.exr ({ctx_udim['n']}x{ctx_udim['n']} tiles)", "_context_preview.jpg", "_strip_bands_Raw.exr", "_modis_bands_Raw.exr"]
        context = dict(source=[S2, CSPLUS, MOD_GQ, MOD_GA], day=sel["day"], size_km=a.context_km,
                       res_m=a.context_res, modis_res_m=a.modis_res, width=cg["width"], height=cg["height"],
                       bounds={k: cg[k] for k in ("lon_min", "lon_max", "lat_min", "lat_max")},
                       earth_uv=earth_uv(cg), udim=ctx_udim, **info,
                       channels="R low clouds, G high clouds (S2 strip only), B S2 weight (1 S2, 0 MODIS)")
        cp = udim_place2d(cg, ctx_udim)
        mtlx.update(context_offset=cp["offset"], context_scale=cp["scale"])

    side = dict(
        request=request, process=process, source=S2, cloud_score=CSPLUS, pass_key=sel["pass_key"],
        scenes=sel["scenes"], strip_scenes=sel.get("strip_scenes") or [],
        center=dict(lat=a.lat, lon=a.lon), size_km=a.size_km, res_m=a.res,
        width=g["width"], height=g["height"], crs="EPSG:4326", row0="north",
        bounds=dict(lon_min=g["lon_min"], lon_max=g["lon_max"], lat_min=g["lat_min"], lat_max=g["lat_max"]),
        day=sel["day"], earth_uv=earth_uv(g), udim=hero_udim, context=context, mtlx=mtlx,
        channels={"_Raw.<UDIM>.exr": "R low clouds (B4*mask, levelled), G high clouds (B10, levelled), B cloud probability, A hero weight",
                  "_bands_Raw.exr": "TOA reflectance " + ",".join(BANDS[:-1]) + " + cloud probability"},
        levels=levels, stats=sel["stats"],
    )
    with open(base + ".json", "w") as f:
        json.dump(side, f, indent=2)
    print("wrote\n  " + "\n  ".join(base + s for s in files + [".json"]))


if __name__ == "__main__":
    main()
