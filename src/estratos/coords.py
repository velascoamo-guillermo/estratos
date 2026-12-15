"""Positions typed by a person: decimal degrees or UTM, turned into latitude and longitude.

UTM points are read as ETRS89 (the datum of the official Spanish maps since 2007), which is
within a metre of WGS84, the datum of the map tiles. Coordinates in older reports are often
ED50: those are NOT shifted here (the shift is about 100 m in Andalusia), so a UTM point
from an old report may be off by that much. The caller labels converted points "ETRS89 assumed".
Degree-minute-second text is never guessed; it is entered by hand as decimal degrees.
"""

import math
import re
from dataclasses import dataclass

# GRS80 (ETRS89's ellipsoid; WGS84 differs by less than a micrometre at this scale).
_A = 6378137.0
_F = 1 / 298.257222101
_N = _F / (2 - _F)
_K0 = 0.9996
_FALSE_EASTING = 500_000.0
_RADIUS = _A / (1 + _N) * (1 + _N**2 / 4 + _N**4 / 64 + _N**6 / 256)

# Krueger series (Karney 2011), 6 terms: inverse transverse Mercator.
_BETA = (
    _N / 2 - 2 * _N**2 / 3 + 37 * _N**3 / 96 - _N**4 / 360 - 81 * _N**5 / 512
    + 96199 * _N**6 / 604800,
    _N**2 / 48 + _N**3 / 15 - 437 * _N**4 / 1440 + 46 * _N**5 / 105
    - 1118711 * _N**6 / 3870720,
    17 * _N**3 / 480 - 37 * _N**4 / 840 - 209 * _N**5 / 4480 + 5569 * _N**6 / 90720,
    4397 * _N**4 / 161280 - 11 * _N**5 / 504 - 830251 * _N**6 / 7257600,
    4583 * _N**5 / 161280 - 108847 * _N**6 / 3991680,
    20648693 * _N**6 / 638668800,
)  # fmt: skip
_DELTA = (
    2 * _N - 2 * _N**2 / 3 - 2 * _N**3 + 116 * _N**4 / 45 + 26 * _N**5 / 45
    - 2854 * _N**6 / 675,
    7 * _N**2 / 3 - 8 * _N**3 / 5 - 227 * _N**4 / 45 + 2704 * _N**5 / 315
    + 2323 * _N**6 / 945,
    56 * _N**3 / 15 - 136 * _N**4 / 35 - 1262 * _N**5 / 105 + 73814 * _N**6 / 2835,
    4279 * _N**4 / 630 - 332 * _N**5 / 35 - 399572 * _N**6 / 14175,
    4174 * _N**5 / 315 - 144838 * _N**6 / 6237,
    601676 * _N**6 / 22275,
)  # fmt: skip

MIN_EASTING = 100_000.0
MAX_EASTING = 900_000.0
MAX_NORTHING = 10_000_000.0
DEFAULT_ZONE = 30
PARSE_ZONES = (29, 30, 31)  # the zones that cover Andalusia

DATUM_NOTE = "ETRS89 assumed"  # the label shown beside a converted UTM point

FORMATS = (
    "accepted formats: decimal degrees 'lat, lon' (for example 37.88, -4.78 or 37,88 -4,78), "
    "or UTM 'easting northing' with an optional zone 29, 30 or 31 (for example 343500 4196000 30). "
    "Degree-minute-second text is not guessed: enter it as decimal degrees"
)


def utm_to_wgs84(easting: float, northing: float, zone: int) -> tuple[float, float]:
    """Latitude and longitude, in degrees, of a northern-hemisphere UTM point."""
    if not 1 <= zone <= 60:
        raise ValueError(f"UTM zone {zone} is not between 1 and 60")
    if not (math.isfinite(easting) and MIN_EASTING <= easting <= MAX_EASTING):
        raise ValueError(f"UTM easting must be between {MIN_EASTING:.0f} and {MAX_EASTING:.0f}")
    if not (math.isfinite(northing) and 0 <= northing <= MAX_NORTHING):
        raise ValueError(f"UTM northing must be between 0 and {MAX_NORTHING:.0f} (north only)")
    xi = northing / (_K0 * _RADIUS)
    eta = (easting - _FALSE_EASTING) / (_K0 * _RADIUS)
    xi_p, eta_p = xi, eta
    for j, beta in enumerate(_BETA, start=1):
        xi_p -= beta * math.sin(2 * j * xi) * math.cosh(2 * j * eta)
        eta_p -= beta * math.cos(2 * j * xi) * math.sinh(2 * j * eta)
    chi = math.asin(math.sin(xi_p) / math.cosh(eta_p))
    lat = chi + sum(d * math.sin(2 * j * chi) for j, d in enumerate(_DELTA, start=1))
    central = (zone - 1) * 6 - 180 + 3
    lon = central + math.degrees(math.atan2(math.sinh(eta_p), math.cos(xi_p)))
    return math.degrees(lat), lon


# After the zone: "N" is the northern-hemisphere mark, and P..X are the latitude bands north of
# the equator ("S" is band S, 32-40 N, the band of Andalusia; "T" is 40-48 N). Neither means
# south: the bands C..M (southern) and O are refused, because this reads the north only.
_BAND = "[NPQRSTUVWX]"
_NUM = r"[-+]?\d+(?:[.,]\d+)?"
_SEP = r"(?:\s*;\s*|,\s*(?=[-+])|,\s+|\s+)"
_POSITION = re.compile(
    rf"(?P<a>{_NUM}){_SEP}(?P<b>{_NUM})"
    rf"(?:{_SEP}(?:(?:zone|zona|huso|z|h)\s*)?(?P<zone>\d{{2}})\s*{_BAND}?)?",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Position:
    lat: float
    lon: float
    from_utm: bool  # the point was converted, so its datum was assumed (`DATUM_NOTE`)
    zone: int | None = None  # the UTM zone used (None for degrees)
    zone_assumed: bool = False  # no zone was typed: `DEFAULT_ZONE` was used


def parse_position(text: str) -> tuple[float, float]:
    """(lat, lon) from decimal degrees or UTM text; `ValueError` naming the accepted formats."""
    position = read_position(text)
    return position.lat, position.lon


def read_position(text: str) -> Position:
    """Like `parse_position`, and says whether the point was converted from UTM."""
    found = _POSITION.fullmatch(text.strip())
    if found is None:
        raise ValueError(f"cannot read a position; {FORMATS}")
    first = float(found["a"].replace(",", "."))
    second = float(found["b"].replace(",", "."))
    zone_text = found["zone"]
    try:
        if zone_text is None and abs(first) <= 90 and abs(second) <= 180:
            return Position(first, second, from_utm=False)
        zone = int(zone_text) if zone_text is not None else DEFAULT_ZONE
        if zone not in PARSE_ZONES:
            raise ValueError(f"UTM zone {zone} is not one of {PARSE_ZONES}")
        lat, lon = utm_to_wgs84(first, second, zone)
        return Position(lat, lon, from_utm=True, zone=zone, zone_assumed=zone_text is None)
    except ValueError as exc:
        raise ValueError(f"{exc}; {FORMATS}") from exc
