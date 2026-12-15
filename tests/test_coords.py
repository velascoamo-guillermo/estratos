"""UTM conversion and position parsing. Made-up positions, one cited reference point."""

import pytest

from estratos.coords import parse_position, read_position, utm_to_wgs84

# Reference values: PROJ 9.8.1 (pyproj 3.8.0), transform EPSG:25830 -> EPSG:4258 (ETRS89 / UTM
# zone 30N to ETRS89 geographic), with always_xy=True. Reproduce with:
#   uvx --from pyproj python -c "import pyproj; print(pyproj.Transformer.from_crs(
#   'EPSG:25830', 'EPSG:4258', always_xy=True).transform(343500, 4196000))"
# The 45 N point is also the closed-form meridian arc at 45 degrees (4 984 944.378 m on GRS80)
# times the zone scale factor 0.9996: 4 982 950.400 m.
PROJ_REFERENCE = [
    (343500.0, 4196000.0, 30, 37.898076472918234, -4.779982575748693),
    (300000.0, 4100000.0, 30, 37.024915488882904, -5.248369280149458),
    (700000.0, 4300000.0, 30, 38.82609253851659, -0.6960749643570474),
    (700000.0, 4200000.0, 29, 37.92558175088684, -6.72447176378648),
]


def test_a_point_on_the_zone_30_central_meridian_has_longitude_minus_3() -> None:
    for northing in (0.0, 4_000_000.0, 4_982_950.4001, 6_000_000.0):
        _, lon = utm_to_wgs84(500_000.0, northing, 30)
        assert lon == pytest.approx(-3.0, abs=1e-9)


def test_the_45_north_meridian_point_matches_the_closed_form_arc() -> None:
    lat, lon = utm_to_wgs84(500_000.0, 4_982_950.400106853, 30)
    assert lat == pytest.approx(45.0, abs=1e-9)
    assert lon == pytest.approx(-3.0, abs=1e-9)


@pytest.mark.parametrize(("easting", "northing", "zone", "lat", "lon"), PROJ_REFERENCE)
def test_documented_reference_points(
    easting: float, northing: float, zone: int, lat: float, lon: float
) -> None:
    got_lat, got_lon = utm_to_wgs84(easting, northing, zone)
    assert got_lat == pytest.approx(lat, abs=1e-6)
    assert got_lon == pytest.approx(lon, abs=1e-6)


def test_zone_29_has_its_own_central_meridian() -> None:
    _, lon = utm_to_wgs84(500_000.0, 4_200_000.0, 29)
    assert lon == pytest.approx(-9.0, abs=1e-9)


def test_zone_31_central_meridian() -> None:
    _, lon = utm_to_wgs84(500_000.0, 4_200_000.0, 31)
    assert lon == pytest.approx(3.0, abs=1e-9)


@pytest.mark.parametrize(
    ("easting", "northing", "zone"),
    [
        (99_999.0, 4_000_000.0, 30),
        (900_001.0, 4_000_000.0, 30),
        (500_000.0, -1.0, 30),
        (500_000.0, 10_000_001.0, 30),
        (500_000.0, 4_000_000.0, 0),
        (500_000.0, 4_000_000.0, 61),
        (float("nan"), 4_000_000.0, 30),
    ],
)
def test_out_of_range_input_raises(easting: float, northing: float, zone: int) -> None:
    with pytest.raises(ValueError):
        utm_to_wgs84(easting, northing, zone)


@pytest.mark.parametrize(
    "text",
    [
        "37.88, -4.78",
        "37.88,-4.78",
        "37.88 -4.78",
        " 37.88 ; -4.78 ",
        "37,88 -4,78",
        "37,88; -4,78",
    ],
)
def test_decimal_degrees_in_every_accepted_spelling(text: str) -> None:
    assert parse_position(text) == pytest.approx((37.88, -4.78))


def test_utm_pair_defaults_to_zone_30() -> None:
    lat, lon = parse_position("343500 4196000")
    assert lat == pytest.approx(37.898076472918234, abs=1e-6)
    assert lon == pytest.approx(-4.779982575748693, abs=1e-6)


@pytest.mark.parametrize(
    "text",
    ["343500 4196000 30", "343500 4196000 30N", "343500, 4196000 zona 30", "343500 4196000 H30"],
)
def test_utm_zone_suffix(text: str) -> None:
    assert parse_position(text) == pytest.approx(parse_position("343500 4196000"))


def test_utm_with_decimal_commas_and_zone_29() -> None:
    lat, lon = parse_position("700000,5 4200000,25 29")
    assert lat == pytest.approx(37.92558175088684, abs=1e-5)
    assert lon == pytest.approx(-6.72447176378648, abs=1e-5)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "hello",
        "37.88",
        "37.88 -4.78 12.5",
        "37°52'48\"N 4°46'48\"W",
        "37 52 48 -4 46 48",
        "91 -4.78",
        "37.88 181",
        "343500 4196000 99",
        "343500 4196000 28",
        "50000 4196000",
        "343500 99999999",
        "37.88; -4.78; 3",
        "nan nan",
    ],
)
def test_garbage_raises_and_names_the_accepted_formats(text: str) -> None:
    with pytest.raises(ValueError) as caught:
        parse_position(text)
    message = str(caught.value)
    assert "decimal degrees" in message and "UTM" in message
    assert "degree-minute-second" in message.lower() or "minute" in message.lower()


@pytest.mark.parametrize("suffix", ["30S", "30 S", "30s", "30T", "30N", "30U", "zona 30S", "H30S"])
def test_northern_band_letters_are_accepted_and_never_mean_south(suffix: str) -> None:
    got = parse_position(f"343500 4196000 {suffix}")
    assert got == pytest.approx(parse_position("343500 4196000 30"))
    assert got[0] > 0  # "S" is latitude band S (32-40 N, Andalusia), not the southern hemisphere


@pytest.mark.parametrize("suffix", ["30M", "30C", "30A", "30O", "30I", "30Z", "30NN"])
def test_southern_or_unknown_band_letters_are_refused(suffix: str) -> None:
    with pytest.raises(ValueError):
        parse_position(f"343500 4196000 {suffix}")


def test_the_zone_used_and_whether_it_was_typed_are_reported() -> None:
    assumed = read_position("343500 4196000")
    assert (assumed.zone, assumed.zone_assumed, assumed.from_utm) == (30, True, True)
    typed = read_position("700000 4200000 29")
    assert (typed.zone, typed.zone_assumed) == (29, False)
    degrees = read_position("37.88, -4.78")
    assert (degrees.zone, degrees.zone_assumed, degrees.from_utm) == (None, False, False)
