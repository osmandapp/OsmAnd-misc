#!/usr/bin/env python3
"""Find the OsmAnd-misc polygons (osm-planet/polygons) containing a point or an OSM object.

Usage:
  find_poly.py 55.7558,37.6173
  find_poly.py 55.7558 37.6173
  find_poly.py "https://www.openstreetmap.org/node/12345"
  find_poly.py "https://www.openstreetmap.org/way/12345"
  find_poly.py "https://www.openstreetmap.org/relation/12345"
  find_poly.py "https://www.openstreetmap.org/#map=15/55.7558/37.6173"
  find_poly.py "https://osmand.net/map?pin=51.39245,16.15461#16/51.39245/16.15461"
  find_poly.py "https://test.osmand.net/map/configure/#2/59.9/-46.1"
  find_poly.py --osm node/12345

Each containing polygon is printed with its OsmAnd map name (from OsmAnd-resources
countries-info/regions.xml) if the polygon has a downloadable map.
"""

import argparse
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

POLY_ROOT = Path.home() / "git" / "OsmAnd-misc" / "osm-planet" / "polygons"
REGIONS_XML = Path.home() / "git" / "OsmAnd-resources" / "countries-info" / "regions.xml"
OSM_API = "https://api.openstreetmap.org/api/0.6"

OSM_URL_RE = re.compile(r"openstreetmap\.org/(node|way|relation)/(\d+)", re.I)
MAP_URL_RE = re.compile(r"#map=\d+(?:\.\d+)?/(-?\d+(?:\.\d+)?)/(-?\d+(?:\.\d+)?)")
FRAGMENT_RE = re.compile(r"#(\d+(?:\.\d+)?)/(-?\d+(?:\.\d+)?)/(-?\d+(?:\.\d+)?)")
PIN_RE = re.compile(r"[?&]pin=(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)")
COORD_RE = re.compile(
    r"^\s*(-?\d+(?:\.\d+)?)[\s,;]+(-?\d+(?:\.\d+)?)\s*$")


# ---------- .poly ----------

def parse_poly(path):
    """-> list of polygons, each a list of rings (ring = list of (lat, lon)).

    Osmosis .poly format: each ring is a block of coordinates terminated by END;
    a bare number starts a new polygon, "!N" marks a hole of polygon N."""
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = f.readlines()
    polys = []   # polys[i] = [outer ring, holes...]
    ring = []
    hole_of = None  # index of the polygon owning the current hole
    for line in lines[1:]:  # first line is the name
        s = line.strip()
        if not s:
            continue
        if s == "END":
            if ring:
                if hole_of is not None and hole_of >= 0:
                    polys[hole_of].append(ring)
                else:
                    polys.append([ring])
                ring = []
            continue
        if line[0] != " " and s.lstrip("!").isdigit():
            hole_of = len(polys) - 1 if s.startswith("!") else None
            continue
        parts = s.split()
        if len(parts) != 2:
            continue
        try:
            # .poly format stores "lon lat" — store as (lat, lon)
            ring.append((float(parts[1]), float(parts[0])))
        except ValueError:
            continue
    return polys


def ring_bbox(ring):
    lats = [p[0] for p in ring]
    lons = [p[1] for p in ring]
    return min(lats), min(lons), max(lats), max(lons)


def bbox_contains(bb, lat, lon):
    return bb[0] <= lat <= bb[2] and bb[1] <= lon <= bb[3]


def point_in_ring(ring, lat, lon):
    """Ray casting. ring: list of (lat, lon)."""
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        yi, xi = ring[i]
        yj, xj = ring[j]
        if ((xi > lon) != (xj > lon)) and (
                lat < (yj - yi) * (lon - xi) / (xj - xi) + yi):
            inside = not inside
        j = i
    return inside


def point_in_poly(polys, lat, lon):
    for rings in polys:
        if not rings:
            continue
        if bbox_contains(ring_bbox(rings[0]), lat, lon) and \
                point_in_ring(rings[0], lat, lon) and \
                not any(point_in_ring(r, lat, lon) for r in rings[1:]):
            return True
    return False


# ---------- input ----------

def parse_osm_ref(text):
    m = OSM_URL_RE.search(text)
    if m:
        return m.group(1), m.group(2)
    return None


def resolve_osm(osm_type, osm_id):
    """Resolve an OSM object to coordinates via the OSM API.

    node -> its own coordinates; way/relation -> centroid of the member nodes
    (fetched with /full)."""
    url = f"{OSM_API}/{osm_type}/{osm_id}" + ("/full" if osm_type != "node" else "")
    root = None
    for attempt in range(1, 6):
        req = urllib.request.Request(url, headers={"User-Agent": "find_poly/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                root = ET.parse(resp).getroot()
            break
        except urllib.error.HTTPError as e:
            if e.code == 404 or e.code == 410:
                sys.exit(f"Object {osm_type}/{osm_id} not found in OSM API"
                         + (" (deleted)" if e.code == 410 else ""))
            print(f"OSM API error {e.code} (attempt {attempt}/5)", file=sys.stderr)
            time.sleep(5 * attempt)
        except Exception as e:
            print(f"OSM API unavailable (attempt {attempt}/5): {e}", file=sys.stderr)
            time.sleep(5 * attempt)
    if root is None:
        sys.exit("OSM API is not responding, try again later")
    if osm_type == "node":
        node = root.find("node")
        if node is None:
            sys.exit(f"Object {osm_type}/{osm_id} not found in OSM API")
        return float(node.get("lat")), float(node.get("lon"))
    nodes = root.findall("node")
    if not nodes:
        sys.exit(f"Object {osm_type}/{osm_id} not found in OSM API or has no nodes")
    lats = [float(n.get("lat")) for n in nodes]
    lons = [float(n.get("lon")) for n in nodes]
    return sum(lats) / len(lats), sum(lons) / len(lons)


def parse_coords(text):
    m = MAP_URL_RE.search(text)
    if m:
        return float(m.group(1)), float(m.group(2))
    m = PIN_RE.search(text)
    if m:
        return float(m.group(1)), float(m.group(2))
    m = FRAGMENT_RE.search(text)
    if m:
        # #zoom/lat/lon, e.g. https://test.osmand.net/map/configure/#2/59.9/-46.1
        return float(m.group(2)), float(m.group(3))
    m = COORD_RE.match(text)
    if m:
        lat, lon = float(m.group(1)), float(m.group(2))
        if abs(lat) > 90 and abs(lon) <= 90:  # lon,lat -> lat,lon
            lat, lon = lon, lat
        return lat, lon
    return None


def resolve_input(arg, osm_arg):
    if osm_arg:
        m = re.match(r"(node|way|relation)/(\d+)", osm_arg, re.I)
        if not m:
            sys.exit(f"Invalid --osm format: {osm_arg} (expected node/123)")
        return resolve_osm(m.group(1).lower(), m.group(2))
    coords = parse_coords(arg)
    if coords:
        # coordinates embedded in the link take precedence over an OSM API lookup
        return coords
    ref = parse_osm_ref(arg)
    if ref:
        return resolve_osm(*ref)
    sys.exit(f"Could not parse input: {arg}")


# ---------- OsmAnd map names ----------

def build_region_names():
    """-> {relative poly path -> [OsmAnd map name, ...]}.

    Parses OsmAnd-resources countries-info/regions.xml and mirrors the naming of
    CountryOcbfGeneration (OsmAnd-tools): download_name = prefix + "_" + name + "_"
    + suffix, where download_prefix/download_suffix inherit from the closest
    ancestor (inner_download_prefix/suffix, "$name" = the region's own name).
    Only regions with a map file are taken (map=yes, or map unset and type absent
    or "map"); the boundary attr (default: region name) links the region to a
    .poly file."""
    poly_keys = {}
    for poly in sorted(POLY_ROOT.rglob("*.poly")):
        rel = str(poly.relative_to(POLY_ROOT).with_suffix(""))
        if poly.stem not in poly_keys:
            poly_keys[poly.stem] = rel
        else:  # duplicate stem: bare name no longer resolves (scanPolygons rule)
            poly_keys.pop(poly.stem, None)
        poly_keys[f"{poly.parent.name}/{poly.stem}"] = rel

    def substitute(value, name):
        return name if value == "$name" else value

    def has_map(elem):
        # join_map_files="yes" regions are assembled by the app from their
        # subregions and have no single downloadable map file.
        if elem.get("join_map_files", "").lower() in ("yes", "true"):
            return False
        value = elem.get("map")
        if value is not None:
            return value.lower() in ("yes", "true")
        region_type = elem.get("type")
        return region_type is None or region_type == "map"

    names = {}

    def walk(elem, parent_prefix, parent_suffix):
        name = elem.get("name")
        prefix = substitute(elem.get("download_prefix"), name)
        if prefix is None:
            prefix = parent_prefix
        suffix = substitute(elem.get("download_suffix"), name)
        if suffix is None:
            suffix = parent_suffix
        inner_prefix = substitute(elem.get("inner_download_prefix"), name)
        if inner_prefix is None:
            inner_prefix = prefix
        inner_suffix = substitute(elem.get("inner_download_suffix"), name)
        if inner_suffix is None:
            inner_suffix = suffix
        if has_map(elem):
            boundary = elem.get("boundary", name)
            rel = poly_keys.get(boundary) if boundary != "no" else None
            if rel:
                download = f"{prefix}_{name}" if prefix else name
                if suffix:
                    download += f"_{suffix}"
                names.setdefault(rel, []).append(download[:1].upper() + download[1:])
        for child in elem:
            if child.tag == "region":
                walk(child, inner_prefix, inner_suffix)

    root = ET.parse(REGIONS_XML).getroot()
    for region in root:
        if region.tag == "region":
            walk(region, "", "")
    return names


# ---------- main ----------

def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", nargs="*", help="coordinates or an OSM object link")
    ap.add_argument("--osm", help="object as node/123, way/123, relation/123")
    args, extra = ap.parse_known_args()
    if any(not COORD_RE.match(t) for t in extra):
        ap.error(f"unknown arguments: {' '.join(extra)}")
    args.input += extra

    if not args.input and not args.osm:
        ap.error("an argument is required: coordinates or an OSM object link")

    lat, lon = resolve_input(" ".join(args.input), args.osm)
    print(f"Point: {lat:.6f}, {lon:.6f}", file=sys.stderr)

    found = []
    for poly in sorted(POLY_ROOT.rglob("*.poly")):
        polys = parse_poly(poly)
        if not point_in_poly(polys, lat, lon):
            continue
        rel = poly.relative_to(POLY_ROOT).with_suffix("")
        bbox_area = ring_bbox(polys[0][0]) if polys and polys[0] else None
        area = (bbox_area[2] - bbox_area[0]) * (bbox_area[3] - bbox_area[1]) \
            if bbox_area else 0
        found.append((len(rel.parts), -area, str(rel)))

    if not found:
        print("Point is not inside any polygon")
        return
    try:
        region_names = build_region_names()
    except (OSError, ET.ParseError) as e:
        print(f"{REGIONS_XML.name} not read ({e}); OsmAnd map names not shown",
              file=sys.stderr)
        region_names = {}
    width = max(len(rel) for _, _, rel in found)
    for _, _, rel in sorted(found):
        names = ", ".join(region_names.get(rel, ()))
        print(f"{rel:<{width}}  {names}" if names else rel)


if __name__ == "__main__":
    main()
