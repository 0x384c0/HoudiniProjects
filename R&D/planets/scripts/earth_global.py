"""Global Earth maps as UDIM sets from NASA Blue Marble Next Generation (500 m) + GEBCO 08 elevation.

NASA serves both as 8 tiles of 90 x 90 degrees (A..D = 180W..90E in 90-degree columns, 1 = north,
2 = south). Each is split into 2 x 2 tiles of 45 degrees -> an 8 x 4 UDIM grid over the Earth's
equirect UVs (u = (lon + 180) / 360, v = (lat + 90) / 180): UDIM column = floor(lon / 45 + 4),
row = floor(lat / 45 + 2). In MaterialX: place2d scale (1/8, 1/4), or texcoord x (8, 4).

  <out>/earth_bmng_2004<MM>_lin_srgb.<UDIM>.exr   colour, 10800^2 per tile, sRGB decoded to linear
                                                  Rec.709, half, DWAA, tiled + mip-mapped
  <out>/earth_gebco08_elev_Raw.<UDIM>.exr        land elevation, 5400^2 per tile, 0..1 = 0..6400 m
                                                  (ocean 0), half, tiled + mip-mapped

The NASA downloads go to <out>/download/ and are deleted once converted. Skips sets that are complete.
Run with the project venv from $HIP:  .venv/Scripts/python.exe scripts/earth_global.py
(out default $HIP_CACHE/textures/earth/global; HIP_CACHE from env or scripts/.env). TOP: /tasks/top/earth_global.
"""

import argparse
import os
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ee_clouds import load_dotenv, write_exr  # noqa: E402

BMNG_URL = "https://assets.science.nasa.gov/content/dam/science/esd/eo/images/bmng/bmng-base/{month_name}/world.2004{month:02d}.3x21600x21600.{tile}.jpg"
GEBCO_URL = "https://assets.science.nasa.gov/content/dam/science/esd/eo/images/bmng/topography/gebco_08_rev_elev_{tile}_grey_geo.tif"
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august",
          "september", "october", "november", "december"]
NASA_TILES = [f"{c}{r}" for r in (1, 2) for c in "ABCD"]
ELEV_MAX_M = 6400.0  # GEBCO grey 255 (checked at Denali / Mont Blanc / Fuji: ~25 m per level)


def udim_of(nasa_tile, qx, qy):
    """UDIM of quadrant (qx, qy) (qy = 0 top) of a NASA 90-degree tile."""
    col = 2 * "ABCD".index(nasa_tile[0]) + qx
    row = (3 if nasa_tile[1] == "1" else 1) - qy
    return 1001 + col + 10 * row


def all_udims():
    return [1001 + c + 10 * r for r in range(4) for c in range(8)]


def srgb_to_linear(a):
    return np.where(a <= 0.04045, a / 12.92, ((a + 0.055) / 1.055) ** 2.4).astype(np.float32)


def fetch(url, path):
    if os.path.isfile(path):
        return path
    tmp = path + ".part"
    print(f"  download {url}", flush=True)
    for attempt in range(5):
        try:
            with urllib.request.urlopen(url, timeout=120) as r, open(tmp, "wb") as f:
                while True:
                    b = r.read(1 << 22)
                    if not b:
                        break
                    f.write(b)
            os.replace(tmp, path)
            return path
        except Exception as e:
            if attempt == 4:
                raise
            print(f"  {url} failed ({e}); retry", flush=True)
            time.sleep(2 ** attempt)


def read_u8(path):
    import OpenImageIO as oiio
    inp = oiio.ImageInput.open(path)
    if not inp:
        raise RuntimeError(f"cannot read {path}: {oiio.geterror()}")
    s = inp.spec()
    a = inp.read_image(0, 0, 0, s.nchannels, oiio.UINT8)
    inp.close()
    return a


def convert(src, base, kind, workers):
    """Split one NASA tile into its 4 UDIM quadrants."""
    a = read_u8(src)
    h = a.shape[0] // 2
    jobs = []
    for qy in range(2):
        for qx in range(2):
            jobs.append((qx, qy))

    def one(q):
        qx, qy = q
        part = a[qy * h:(qy + 1) * h, qx * h:(qx + 1) * h].astype(np.float32) / 255.0
        path = f"{base}.{udim_of(kind[1], qx, qy)}.exr"
        if kind[0] == "color":
            write_exr(path, srgb_to_linear(part[..., :3]), ["R", "G", "B"], {}, mip=True, compression="dwaa")
        else:
            write_exr(path, part[..., :1], ["R"], {}, mip=True, compression="zips")
        return path

    with ThreadPoolExecutor(workers) as pool:
        for p in pool.map(one, jobs):
            print(f"  wrote {p}", flush=True)


def build_set(name, base, url_of, ext, dl, workers, keep):
    missing = [u for u in all_udims() if not os.path.isfile(f"{base}.{u}.exr")]
    if not missing:
        print(f"{name}: complete, skipping")
        return
    print(f"{name}: {len(missing)} of 32 UDIM tiles missing", flush=True)
    for t in NASA_TILES:
        need = [udim_of(t, qx, qy) for qy in range(2) for qx in range(2)]
        if not any(u in missing for u in need):
            continue
        src = fetch(url_of(t), os.path.join(dl, f"{name}_{t}{ext}"))
        convert(src, base, (name, t), workers)
        if not keep:
            os.remove(src)


def main():
    load_dotenv()
    hc = os.environ.get("HIP_CACHE")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", default=os.path.join(hc, "textures", "earth", "global") if hc else None)
    p.add_argument("--month", type=int, default=7, help="Blue Marble month 1..12 (default 7 = July 2004, matches summer clouds / ground)")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--keep-downloads", action="store_true", help="keep the NASA files in <out>/download")
    a = p.parse_args()
    if not a.out:
        sys.exit("need --out (HIP_CACHE not found)")
    dl = os.path.join(a.out, "download")
    os.makedirs(dl, exist_ok=True)
    t0 = time.time()
    build_set("color", os.path.join(a.out, f"earth_bmng_2004{a.month:02d}_lin_srgb"),
              lambda t: BMNG_URL.format(month_name=MONTHS[a.month - 1], month=a.month, tile=t), ".jpg",
              dl, a.workers, a.keep_downloads)
    build_set("elev", os.path.join(a.out, "earth_gebco08_elev_Raw"),
              lambda t: GEBCO_URL.format(tile=t), ".tif", dl, a.workers, a.keep_downloads)
    if not a.keep_downloads and not os.listdir(dl):
        os.rmdir(dl)
    print(f"done in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
