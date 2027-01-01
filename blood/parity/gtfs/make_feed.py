"""Write a made-up GTFS zip the size of CTA's: `python make_feed.py OUT.zip [--trips N]`.

Every value is invented, and drawn from a fixed seed. What the load and the trip picker depend on is like CTA's: the
files and columns, quoted stop names with commas, empty optional fields, times past 24:00, trips that tie on route and
start, shape IDs that end in a five-digit pattern, and services that change on exception dates. The dates span both
clock changes (1 November 2026 and 14 March 2027).
"""

import argparse
import io
import random
import zipfile
from pathlib import Path

ROUTES = 130
STOPS = 11_000
PICK = "682"
SERVICES = {  # Service ID: the weekdays it runs on, Monday first.
    f"{PICK}01": "1,1,1,1,1,0,0",
    f"{PICK}02": "0,0,0,0,0,1,0",
    f"{PICK}03": "0,0,0,0,0,0,1",
    f"{PICK}04": "1,1,1,1,0,0,0",
    f"{PICK}05": "0,0,0,0,1,0,0",
}
FIRST, LAST = "20261015", "20270331"
NAMES = ("Clark", "Halsted", "Ashland", "Western", "Pulaski", "Cicero", "Belmont", "Fullerton", "Cermak", "Garfield")


def clock(seconds: int) -> str:
    return f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"


def small_files(rng: random.Random) -> dict[str, str]:
    files = {
        "agency.txt": "agency_id,agency_name,agency_url,agency_timezone,agency_lang,agency_phone,agency_fare_url\n"
        "50066,Made-up Transit,http://example.com,America/Chicago,en,555-0100,\n",
        "calendar.txt": "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
        + "".join(f"{service},{days},{FIRST},{LAST}\n" for service, days in SERVICES.items()),
        "calendar_dates.txt": "service_id,date,exception_type\n"
        + "".join(
            f"{PICK}{service},{day},{kind}\n"
            for day, service, kind in [
                ("20261126", "01", 2),
                ("20261126", "04", 2),
                ("20261126", "03", 1),
                ("20261225", "01", 2),
                ("20261225", "05", 2),
                ("20261225", "03", 1),
                ("20270402", "03", 1),
            ]
        ),
        "frequencies.txt": "trip_id,start_time,end_time,headway_secs\n",
        "transfers.txt": "from_stop_id,to_stop_id,transfer_type\n"
        + "".join(f"{1000 + n},{1001 + n},{n % 4}\n" for n in range(400)),
        "developers_license_agreement.htm": "<html><body>Licence</body></html>\n",
    }
    stops = [
        "stop_id,stop_code,stop_name,stop_desc,stop_lat,stop_lon,location_type,parent_station,wheelchair_boarding\n"
    ]
    for n in range(STOPS):
        a, b = rng.sample(NAMES, 2)
        lat, lon = 41.64 + rng.random() * 0.4, -87.85 + rng.random() * 0.3
        description = f'"{a} & {b}, {rng.choice(["Northbound", "Southbound"])}, ""near"" side"' if n % 3 else ""
        stops.append(f"{1000 + n},{1000 + n},{a} & {b},{description},{lat:.8f},{lon:.8f},0,,{n % 3}\n")
    routes = ["agency_id,route_id,route_short_name,route_long_name,route_type,route_url,route_color,route_text_color\n"]
    for n in range(ROUTES):
        kind = 1 if n >= ROUTES - 8 else 3
        routes.append(f"50066,{n + 1},{n + 1},{rng.choice(NAMES)},{kind},http://example.com/{n + 1}/,565a5c,ffffff\n")
    return files | {"stops.txt": "".join(stops), "routes.txt": "".join(routes)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--trips", type=int, default=62_000)
    args = parser.parse_args()
    rng = random.Random(682)  # noqa: S311 - repeatable, not a secret
    trips, times, shapes = io.StringIO(), io.StringIO(), io.StringIO()
    trips.write(
        "route_id,service_id,trip_id,direction_id,block_id,shape_id,direction,wheelchair_accessible,schd_trip_id\n"
    )
    times.write(
        "trip_id,arrival_time,departure_time,stop_id,stop_sequence,stop_headsign,pickup_type,shape_dist_traveled\n"
    )
    shapes.write("shape_id,shape_pt_lat,shape_pt_lon,shape_pt_sequence,shape_dist_traveled\n")
    patterns = []  # Per route, four patterns: the shape ID, its first stop, how many stops and where its bus goes.
    for route in range(ROUTES):
        patterns.append([])
        for n in range(4):
            shape = f"{PICK}{route * 7 + n + 1:05d}"
            patterns[route].append((shape, rng.randrange(STOPS - 130), rng.randint(40, 105), rng.choice(NAMES)))
            lat, lon = 41.64 + rng.random() * 0.4, -87.85 + rng.random() * 0.3
            for point in range(1, rng.randint(300, 900)):
                lat, lon = lat + rng.uniform(-2e-4, 4e-4), lon + rng.uniform(-3e-4, 3e-4)
                shapes.write(f"{shape},{lat:.8f},{lon:.8f},{point},{point * 97}\n")
    services = list(SERVICES)
    for n in range(args.trips):
        route = rng.randrange(ROUTES)
        which = rng.randrange(4)
        shape, first_stop, stops, headsign = patterns[route][which]
        trip = f"{PICK}{n:07d}"
        direction = "North" if which % 2 == 0 else "South"
        shape_field = "" if n % 997 == 0 else shape
        trips.write(
            f"{route + 1},{rng.choices(services, (40, 20, 18, 17, 5))[0]},{trip},{which % 2},{PICK}{n % 2900:09d},"
            f"{shape_field},{direction},1,{n}\n"
        )
        # Starts fall on whole minutes from 00:10 to 28:30, so many trips of a route tie.
        at = rng.randrange(10, 28 * 60 + 30) * 60
        distance = 0
        for stop in range(stops):
            sign = headsign if stop % 9 else ""
            times.write(f"{trip},{clock(at)},{clock(at)},{1000 + first_stop + stop},{stop + 1},{sign},0,{distance}\n")
            at += rng.randint(25, 110)
            distance += rng.randint(400, 1800)
    files = small_files(rng) | {
        "trips.txt": trips.getvalue(),
        "stop_times.txt": times.getvalue(),
        "shapes.txt": shapes.getvalue(),
    }
    with zipfile.ZipFile(args.out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    for name, text in files.items():
        print(f"{name}: {text.count(chr(10)) - 1} rows, {len(text) / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
