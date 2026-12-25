"""Road distance and time between points, with a rough estimate when the road service is down."""
import math
from collections import namedtuple

from agents.routes import Drive, distance
from providers.geoapify import matrix
from providers.provider import ProviderError
from travel.limits import ACCESS_KM, ROUGH_ROAD_FACTOR, ROUGH_ROAD_KMH

Point = namedtuple("Point", "lat lon")


def rough(a, b) -> Drive:
    km = distance((a.lat, a.lon), (b.lat, b.lon)) * ROUGH_ROAD_FACTOR
    return Drive(km, math.ceil(km * 60 / ROUGH_ROAD_KMH), True)


def around(point, km):
    """Four points north, south, east and west of one."""
    north, east = km / 111, km / (111 * math.cos(math.radians(point.lat)))
    return [Point(point.lat + north, point.lon), Point(point.lat - north, point.lon),
            Point(point.lat, point.lon + east), Point(point.lat, point.lon - east)]


def cut_off(table):
    return [i for i, row in enumerate(table) if all(drive is None for drive in row)]


def reach(points, table, ask):
    """Fill the rows of points with no road at all, such as the middle of an airfield, from points around them."""
    for km in ACCESS_KM:
        if not (lost := cut_off(table)):
            break
        near = ask([spot for i in lost for spot in around(points[i], km)])
        for n, i in enumerate(lost):
            table[i] = [min((drive for drive in column if drive), key=lambda drive: drive.minutes, default=None)
                        for column in zip(*near[4 * n:4 * n + 4])]
    return table


def turned(table):
    return [list(column) for column in zip(*table)]


def drives(sources, targets) -> list[list[Drive | None]]:
    """One row per source. Points have .lat and .lon. None means there is no road."""
    if not sources or not targets:
        return [[] for _ in sources]
    try:
        table = matrix(sources, targets)
    except ProviderError:
        return [[rough(a, b) for b in targets] for a in sources]
    # The side with fewer cut-off points is the likelier cause, so it is tried first.
    sides = [(len(cut_off(turned(table))), "targets"), (len(cut_off(table)), "sources")]
    for _, side in sorted(sides, key=lambda row: row[0]):
        try:
            if side == "sources":
                table = reach(sources, table, lambda spots: matrix(spots, targets))
            else:
                table = turned(reach(targets, turned(table), lambda spots: turned(matrix(sources, spots))))
        except ProviderError:
            pass  # still no road known
    return table
