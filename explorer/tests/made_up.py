"""Made-up patterns and pings for the explorer's tests."""

import math
from datetime import datetime, timedelta

from chicago_streets.labels.labeller import Stop
from chicago_streets.labels.replay import Committed, Version

T0 = datetime(2026, 12, 17, 15, 0, 0)  # Naive UTC: 09:00 in Chicago.
V1 = datetime(2026, 12, 1)
HOME = (41.88, -87.63)


def east(feet):
    """A point `feet` east of HOME."""
    return (HOME[0], HOME[1] + feet / (364_000 * math.cos(math.radians(HOME[0]))))


def stops(*points):
    """A pattern's stops from (stpid, pdist) pairs, each `pdist` feet east of HOME."""
    return tuple(
        Stop(seq=n + 1, stpid=stpid, pdist=pdist, lat=east(pdist)[0], lon=east(pdist)[1])
        for n, (stpid, pdist) in enumerate(points)
    )


# Pattern 2 leaves pattern 1 after S2 and is 500 ft shorter up to it.
PATTERNS = {
    (1, V1): stops(("S1", 0.0), ("S2", 1000.0), ("S3", 2000.0), ("S4", 3000.0), ("S5", 9000.0)),
    (2, V1): stops(("D1", 0.0), ("S2", 500.0), ("D3", 1500.0), ("D4", 2500.0)),
}
VERSIONS = {pid: [Version(first_seen=V1, last_seen=datetime(2026, 12, 20))] for pid in (1, 2)}


def ping(seconds, pdist, *, pid=1, at=None):
    """A position `seconds` after T0, where its `pdist` says unless `at` gives another place."""
    lat, lon = at or east(pdist)
    tmstmp = T0 + timedelta(seconds=seconds)
    return Committed(tmstmp=tmstmp, known_at=tmstmp + timedelta(seconds=5), pid=pid, pdist=pdist, lat=lat, lon=lon)
