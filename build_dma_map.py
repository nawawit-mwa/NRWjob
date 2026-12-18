"""
build_dma_map.py
สร้าง static/data/dma_map.topojson สำหรับแผนที่ DMA ในหน้า "ติดตาม MNF/RTU รายวัน" (monitoring.html)

  - ขอบเขต DMA จากไฟล์ TopoJSON ต้นทาง (เช่น dmz_fixed.topojson, object "dmz", คีย์ BLOCKNAME = BBZZBB)
  - เติมจุดแสดงผลของแต่ละ DMA (lx, ly = representative point — อยู่ในพื้นที่ DMA เสมอแม้รูปทรงเว้า)
  - แนบตาราง RTU → DMA (I) จาก static/data/nf_yearly_stats.json (ข้อมูล WLMA CORE_AREA_RTU ที่มากับไฟล์ NF)
    เก็บไว้ที่ key "rtu_dma" ระดับบนสุดของ TopoJSON

วิธีใช้:
    python build_dma_map.py "C:\\path\\dmz_fixed.topojson"
    python build_dma_map.py <topojson> --stats static/data/nf_yearly_stats.json --out static/data/dma_map.topojson
ต้องมี shapely (pip install shapely) — ใช้ที่เครื่องผู้ใช้เท่านั้น Render ไม่ต้องติดตั้ง
รันใหม่เมื่อ: ได้ไฟล์ขอบเขต DMA ชุดใหม่ หรือแปลงไฟล์ NF รอบใหม่ (รายชื่อ RTU ↔ DMA เปลี่ยน)
"""

import argparse
import json
import os
import re
import sys

try:
    from shapely.geometry import MultiPolygon, Polygon
    from shapely.validation import make_valid
except ImportError:
    sys.exit("ต้องติดตั้ง shapely ก่อน: pip install shapely")

DMA_I_RE = re.compile(r"^(\d{2})-(\d{2})-(\d{2})\(I\)$")


def decode_topology(topo, obj_name):
    sx, sy = topo["transform"]["scale"]
    tx, ty = topo["transform"]["translate"]

    def arc_pts(a):
        x = y = 0
        out = []
        for dx, dy in a:
            x += dx
            y += dy
            out.append((x * sx + tx, y * sy + ty))
        return out

    arcs = [arc_pts(a) for a in topo["arcs"]]

    def ring(idx):
        pts = []
        for i in idx:
            a = arcs[i] if i >= 0 else arcs[~i][::-1]
            pts.extend(a if not pts else a[1:])
        return pts

    def poly(rings):
        rs = [ring(r) for r in rings]
        rs = [r for r in rs if len(r) >= 4]        # ข้ามชิ้นเสื่อม (2–3 จุด)
        return Polygon(rs[0], rs[1:]) if rs else None

    for g in topo["objects"][obj_name]["geometries"]:
        if g["type"] == "Polygon":
            shp = poly(g["arcs"])
        elif g["type"] == "MultiPolygon":
            parts = [p for p in (poly(x) for x in g["arcs"]) if p is not None]
            shp = MultiPolygon(parts) if len(parts) > 1 else (parts[0] if parts else None)
        else:
            shp = None
        yield g, shp


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("topojson", help="ไฟล์ขอบเขต DMA (TopoJSON)")
    ap.add_argument("--object", default=None, help="ชื่อ object ใน TopoJSON (ค่าเริ่มต้น = object แรก)")
    ap.add_argument("--stats", default=os.path.join(here, "static", "data", "nf_yearly_stats.json"))
    ap.add_argument("--out", default=os.path.join(here, "static", "data", "dma_map.topojson"))
    args = ap.parse_args()

    with open(args.topojson, encoding="utf-8") as f:
        topo = json.load(f)
    obj_name = args.object or next(iter(topo["objects"]))

    n = bad = 0
    for g, shp in decode_topology(topo, obj_name):
        p = g.get("properties") or {}
        code = str(p.get("BLOCKNAME") or "").strip()
        if not code:
            continue
        new_props = {"c": code}
        if shp is not None:
            if not shp.is_valid:
                shp = make_valid(shp)
                bad += 1
            pt = shp.representative_point()
            new_props["lx"] = round(pt.x, 6)
            new_props["ly"] = round(pt.y, 6)
        g["properties"] = new_props          # เก็บแค่ที่หน้าเว็บใช้ — ไฟล์เล็กลง
        g.pop("id", None)
        n += 1

    rtu_dma = {}
    if os.path.exists(args.stats):
        with open(args.stats, encoding="utf-8") as f:
            stats = json.load(f)
        for r in stats.get("rows", []):
            ds = []
            for part in str(r.get("d") or "").split(","):
                m = DMA_I_RE.match(part.strip())
                if m:
                    ds.append("".join(m.groups()))
            if ds:
                rtu_dma[r["r"]] = ds
    else:
        print(f"ไม่พบ {args.stats} — หน้าเว็บจะใช้รหัส DMA จากชื่อตู้ (DM-BB-ZZ-BB-..) แทน")
    topo["rtu_dma"] = rtu_dma

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(topo, f, ensure_ascii=False, separators=(",", ":"))
    print(f"เขียน {args.out} ({os.path.getsize(args.out) / 1024:.0f} KB)")
    print(f"  DMA {n} แห่ง (ซ่อม geometry {bad}) · RTU→DMA (I) {len(rtu_dma)} ตู้")


if __name__ == "__main__":
    main()
