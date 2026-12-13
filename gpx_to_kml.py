import glob
import hashlib
import os
import re
import sys
from pathlib import Path

import gpxpy
import requests
import simplekml


def convert(path):
    path = Path(path)

    root_dir = path.resolve().parent.parent
    kml_dir = root_dir / "kml"
    kmz_dir = root_dir / "kmz"
    kml_dir.mkdir(exist_ok=True)
    kmz_dir.mkdir(exist_ok=True)
    kml_path = kml_dir / f"{path.stem}.kml"
    kmz_path = kmz_dir / f"{path.stem}.kmz"

    gpx_mtime = path.stat().st_mtime
    if (
        kml_path.exists()
        and kmz_path.exists()
        and kml_path.stat().st_mtime == gpx_mtime
        and kmz_path.stat().st_mtime == gpx_mtime
    ):
        return

    with path.open(encoding="utf-8") as file:
        gpx = gpxpy.parse(file)

    kml = simplekml.Kml(name=path.name)
    default_name = path.name

    for track in gpx.tracks:
        placemark = kml.newmultigeometry(name=track.name or default_name)
        for segment in track.segments:
            placemark.newlinestring(
                coords=[
                    (point.longitude, point.latitude, point.elevation or 0)
                    for point in segment.points
                ]
            )

    for route in gpx.routes:
        kml.newlinestring(
            name=route.name or default_name,
            coords=[
                (point.longitude, point.latitude, point.elevation or 0)
                for point in route.points
            ],
        )

    kml.save(kml_path)
    kml.savekmz(kmz_path)
    os.utime(kml_path, (gpx_mtime, gpx_mtime))
    os.utime(kmz_path, (gpx_mtime, gpx_mtime))


POINT_RE = re.compile(r'<(?:trkpt|rtept)\s+lat="([^"]+)"\s+lon="([^"]+)"')
TOUR_ID_RE = re.compile(r"-(\d+)$")


def fingerprint(path):
    text = Path(path).read_text(encoding="utf-8")
    points = POINT_RE.findall(text)
    if not points:
        return None
    digest = hashlib.sha256()
    for lat, lon in points:
        digest.update(f"{float(lat):.5f},{float(lon):.5f};".encode())
    return digest.hexdigest()


def tour_id(path):
    match = TOUR_ID_RE.search(Path(path).stem)
    return int(match.group(1)) if match else float("inf")


def komoot_auth():
    """Log in with KOMOOT_EMAIL/KOMOOT_PASSWORD; return a basic-auth pair or None."""
    email = os.environ.get("KOMOOT_EMAIL")
    password = os.environ.get("KOMOOT_PASSWORD")
    if not email or not password:
        return None
    response = requests.get(
        f"https://api.komoot.de/v006/account/email/{email}/",
        auth=(email, password),
        timeout=30,
    )
    if response.status_code != 200:
        print(f"komoot login failed ({response.status_code}); duplicates are only removed locally")
        return None
    data = response.json()
    return data["username"], data["password"]


def delete_tour(auth, tour):
    if os.environ.get("KOMOOT_DRY_RUN"):
        print(f"  dry run: would delete tour {tour} on komoot")
        return False
    response = requests.delete(
        f"https://api.komoot.de/v007/tours/{tour}", auth=auth, timeout=30
    )
    if response.status_code in (200, 204, 404):
        return True
    print(f"  could not delete tour {tour} on komoot: {response.status_code} {response.text[:200]}")
    return False


def remove_duplicates(filenames):
    """Delete tours whose track matches another tour, on komoot and locally; keep the oldest tour ID."""
    groups = {}
    for filename in filenames:
        key = fingerprint(filename)
        if key is not None:
            groups.setdefault(key, []).append(filename)

    duplicate_groups = [group for group in groups.values() if len(group) > 1]
    if not duplicate_groups:
        return filenames

    auth = komoot_auth()
    if auth is None:
        print("No komoot login; duplicate tours stay on komoot and are only removed locally")

    removed = set()
    for group in duplicate_groups:
        group.sort(key=lambda name: (tour_id(name), name))
        kept = Path(group[0]).name
        for duplicate in group[1:]:
            print(f"Duplicate {Path(duplicate).name} (same as {kept})")
            duplicate_id = tour_id(duplicate)
            if auth is not None and duplicate_id != float("inf"):
                if not delete_tour(auth, duplicate_id):
                    continue
                print(f"  deleted tour {duplicate_id} on komoot")
            Path(duplicate).unlink()
            removed.add(duplicate)
    return [name for name in filenames if name not in removed]


def sync_deletions(patterns):
    gpx_stems = set()
    root_dir = None
    for pattern in patterns:
        for filename in glob.glob(pattern):
            path = Path(filename)
            gpx_stems.add(path.stem)
            root_dir = path.resolve().parent.parent

    if root_dir is None:
        return

    for dir_name, suffix in (("kml", ".kml"), ("kmz", ".kmz")):
        directory = root_dir / dir_name
        if not directory.exists():
            continue
        for existing in directory.glob(f"*{suffix}"):
            if existing.stem not in gpx_stems:
                existing.unlink()


if __name__ == "__main__":
    patterns = sys.argv[1:] or ["*.gpx"]
    filenames = [
        filename
        for pattern in patterns
        for filename in glob.glob(pattern) or [pattern]
    ]
    for filename in remove_duplicates(filenames):
        convert(filename)
    sync_deletions(patterns)
