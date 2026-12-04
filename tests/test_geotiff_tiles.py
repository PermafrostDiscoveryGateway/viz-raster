import json
import subprocess
import sys

import morecantile
import numpy as np
import pytest
import rasterio
from PIL import Image
from rasterio.transform import from_bounds

from pdgraster import (
    Palette,
    calculate_source_ranges,
    describe_sources,
    render_geotiff_tile,
    tile_from_rasters,
)

NODATA = -9999.0
GRAY = Palette(["#000000", "#ffffff"], "#ffffff00")
WGS = morecantile.tms.get("WGS1984Quad")


def write_tif(path, data, bounds, crs="EPSG:4326", nodata=NODATA):
    data = np.asarray(data, dtype="float32")
    if data.ndim == 2:
        data = data[np.newaxis]
    count, height, width = data.shape
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=height,
        width=width,
        count=count,
        dtype="float32",
        crs=crs,
        transform=from_bounds(*bounds, width, height),
        nodata=nodata,
    ) as dst:
        dst.write(data)
    return path


def cut(sources, out, tile, tms=WGS, **kwargs):
    """tile_from_rasters for a morecantile tile, 256 x 256."""
    return tile_from_rasters(
        sources,
        out,
        bounds=tms.xy_bounds(tile),
        crs=tms.rasterio_crs,
        shape=(256, 256),
        **kwargs,
    )


def render(tif, png, value_range=(0, 3), nodata=None, band=1, **kwargs):
    return render_geotiff_tile(
        tif,
        png,
        band=band,
        value_range=value_range,
        palette=GRAY,
        nodata=nodata,
        **kwargs,
    )


def rgba(path, row, col):
    return Image.open(path).convert("RGBA").getpixel((col, row))


def gray(value, lo, hi):
    """The color WebImage gives value with the GRAY palette and range."""
    return tuple(int(c) for c in GRAY.rgba_list[int((value - lo) * 255 / (hi - lo))])


def quadrants(size=64):
    """NW=0, NE=nodata, SW=2, SE=3"""
    h = size // 2
    data = np.empty((size, size), dtype="float32")
    data[:h, :h] = 0
    data[:h, h:] = NODATA
    data[h:, :h] = 2
    data[h:, h:] = 3
    return data


@pytest.mark.parametrize(
    "tms_id, parent",
    [("WGS1984Quad", (1, 0, 2)), ("WebMercatorQuad", (1, 1, 2))],
)
def test_tiles_align_with_bounds_and_nodata_is_transparent(tmp_path, tms_id, parent):
    # Source exactly covers one z2 tile, so each z3 child is one quadrant.
    tms = morecantile.tms.get(tms_id)
    parent = morecantile.Tile(*parent)
    src = write_tif(
        tmp_path / "in.tif", quadrants(), tms.xy_bounds(parent), crs=tms.rasterio_crs
    )
    x, y = parent.x * 2, parent.y * 2
    children = {
        "nw": morecantile.Tile(x, y, 3),
        "ne": morecantile.Tile(x + 1, y, 3),
        "sw": morecantile.Tile(x, y + 1, 3),
        "se": morecantile.Tile(x + 1, y + 1, 3),
    }

    # NE is all nodata -> nothing written
    assert cut([src], tmp_path / "ne.tif", children["ne"], tms) is None
    assert not (tmp_path / "ne.tif").exists()
    for name, value in (("nw", 0), ("sw", 2), ("se", 3)):
        tif = cut([src], tmp_path / f"{name}.tif", children[name], tms)
        png = render(tif, tmp_path / f"{name}.png")
        assert rgba(png, 128, 128) == gray(value, 0, 3)

    tif = cut([src], tmp_path / "parent.tif", parent, tms)
    png = render(tif, tmp_path / "parent.png")
    assert Image.open(png).size == (256, 256)
    assert rgba(png, 64, 192)[3] == 0  # NE quadrant transparent
    assert rgba(png, 64, 64) == gray(0, 0, 3)
    assert rgba(png, 192, 192) == gray(3, 0, 3)
    with rasterio.open(tif) as ds:
        assert ds.crs == tms.rasterio_crs
        assert ds.dtypes == ("float32",)
        assert np.isnan(ds.nodata)
        assert np.allclose(ds.bounds, tms.xy_bounds(parent))


def test_tile_in_gap_between_sources_is_empty(tmp_path):
    a = write_tif(tmp_path / "a.tif", np.ones((16, 16)), (-170, 0, -160, 10))
    b = write_tif(tmp_path / "b.tif", np.ones((16, 16)) * 2, (160, 0, 170, 10))

    # z3 tiles are 22.5 deg wide: only the outermost columns have data
    assert cut([a, b], tmp_path / "gap.tif", morecantile.Tile(7, 3, 3)) is None
    assert cut([a, b], tmp_path / "west.tif", morecantile.Tile(0, 3, 3))
    assert cut([a, b], tmp_path / "east.tif", morecantile.Tile(15, 3, 3))


def test_overlapping_sources_use_pixel_selection(tmp_path):
    bounds = WGS.xy_bounds(morecantile.Tile(8, 3, 3))
    low = write_tif(tmp_path / "low.tif", np.ones((16, 16)), bounds)
    high = write_tif(tmp_path / "high.tif", np.ones((16, 16)) * 5, bounds)
    tile = morecantile.Tile(8, 3, 3)

    def value(**kwargs):
        out = tmp_path / "out.tif"
        cut([low, high], out, tile, overwrite=True, **kwargs)
        with rasterio.open(out) as ds:
            return set(np.unique(ds.read(1)))

    assert value() == {1}
    assert value(pixel_selection="highest") == {5}
    with pytest.raises(ValueError, match="pixel_selection"):
        value(pixel_selection="nope")


def test_projected_source_is_written_in_requested_crs(tmp_path):
    # A patch of northern Alaska/Canada in polar stereographic
    src = write_tif(
        tmp_path / "polar.tif",
        np.arange(32 * 32, dtype="float32").reshape(32, 32),
        (-2_400_000, -500_000, -2_000_000, -100_000),
        crs="EPSG:3413",
    )
    [info] = describe_sources([src], crs=WGS.rasterio_geographic_crs)
    tile = next(iter(WGS.tiles(*info["bounds"], [4])))

    tif = cut([src], tmp_path / "t.tif", tile)

    with rasterio.open(tif) as ds:
        assert ds.crs.to_epsg() == 4326


@pytest.mark.parametrize("nodata_val", [0, -9999.0, -9999.9, 0.1, -3.4e38, np.nan])
@pytest.mark.parametrize("value_range", [(0, 10), (None, None)])
def test_nodata_values_are_transparent(tmp_path, nodata_val, value_range):
    tile = morecantile.Tile(8, 3, 3)
    data = np.full((16, 16), nodata_val, dtype="float32")
    data[8:] = 5
    data[8:, 8:] = 10
    src = write_tif(tmp_path / "in.tif", data, WGS.xy_bounds(tile), nodata=None)
    nodata = None if np.isnan(nodata_val) else nodata_val

    tif = cut([src], tmp_path / "t.tif", tile)
    png = render(tif, tmp_path / "t.png", value_range=value_range, nodata=nodata)

    alpha = np.asarray(Image.open(png))[..., 3]
    assert (alpha[:128] == 0).all()
    assert (alpha[128:] == 255).all()
    # With no range given, nodata must not stretch the color scale
    lo, hi = (0, 10) if value_range[0] is not None else (5, 10)
    assert rgba(png, 192, 64) == gray(5, lo, hi)
    assert rgba(png, 192, 192) == gray(10, lo, hi)


@pytest.mark.parametrize("file_nodata", [NODATA, -9999.9, None])
def test_file_nodata_becomes_nan_and_transparent(tmp_path, file_nodata):
    tile = morecantile.Tile(8, 3, 3)
    data = np.full((16, 16), 2, dtype="float32")
    data[:8] = np.nan if file_nodata is None else file_nodata
    src = write_tif(tmp_path / "in.tif", data, WGS.xy_bounds(tile), nodata=file_nodata)

    tif = cut([src], tmp_path / "t.tif", tile)
    png = render(tif, tmp_path / "t.png")

    with rasterio.open(tif) as ds:
        assert np.isnan(ds.nodata)
        assert np.isnan(ds.read(1)[:128]).all()
    assert rgba(png, 64, 128)[3] == 0
    assert rgba(png, 192, 128) == gray(2, 0, 3)


def test_all_nodata_band_writes_no_png(tmp_path):
    tile = morecantile.Tile(8, 3, 3)
    data = np.zeros((2, 16, 16), dtype="float32")
    data[1] = 7
    src = write_tif(tmp_path / "in.tif", data, WGS.xy_bounds(tile))
    tif = cut([src], tmp_path / "t.tif", tile)

    assert render(tif, tmp_path / "b1.png", nodata=0) is None
    assert not (tmp_path / "b1.png").exists()
    assert render_geotiff_tile(
        tif, tmp_path / "b2.png", band=2, value_range=(0, 10), palette=GRAY, nodata=0
    )
    with pytest.raises(ValueError, match="Invalid band"):
        render_geotiff_tile(
            tif, tmp_path / "x.png", band=3, value_range=(0, 1), palette=GRAY
        )


def test_existing_outputs_are_reused_unless_overwrite(tmp_path):
    tile = morecantile.Tile(8, 3, 3)
    src = write_tif(tmp_path / "in.tif", np.ones((8, 8)), WGS.xy_bounds(tile))
    tif = cut([src], tmp_path / "t.tif", tile)
    png = render(tif, tmp_path / "t.png")
    tif_time, png_time = tif.stat().st_mtime_ns, png.stat().st_mtime_ns

    assert cut([src], tif, tile) == tif
    assert render(tif, png) == png
    assert (tif.stat().st_mtime_ns, png.stat().st_mtime_ns) == (tif_time, png_time)

    cut([src], tif, tile, overwrite=True)
    render(tif, png, overwrite=True)
    assert tif.stat().st_mtime_ns != tif_time
    assert png.stat().st_mtime_ns != png_time


def test_outputs_can_go_in_new_directories(tmp_path):
    tile = morecantile.Tile(8, 3, 3)
    src = write_tif(tmp_path / "in.tif", np.ones((8, 8)), WGS.xy_bounds(tile))

    tif = cut([src], tmp_path / "geotiff" / "3" / "8" / "3.tif", tile)
    png = render(tif, tmp_path / "web_tiles" / "3" / "8" / "3.png")

    assert tif.is_file() and png.is_file()


def test_describe_sources(tmp_path):
    big = write_tif(tmp_path / "big.tif", np.ones((600, 600)), (-100, 0, -99, 1))
    small = write_tif(tmp_path / "small.tif", np.ones((8, 8)), (10, 20, 11, 21))

    a, b = describe_sources([big, small])

    assert np.allclose(a["bounds"], (-100, 0, -99, 1))
    assert (a["count"], a["nodata"], a["band_names"]) == (1, NODATA, ["band_1"])
    assert a["has_overviews"] is False  # > 512 px without overviews
    assert b["has_overviews"] is True  # too small to need them

    three = write_tif(tmp_path / "three.tif", np.ones((3, 8, 8)), (0, 0, 1, 1))
    with pytest.raises(ValueError, match="same number of bands"):
        describe_sources([small, three])


def test_calculate_source_ranges_ignore_nodata(tmp_path):
    a = np.full((2, 16, 16), NODATA, dtype="float32")
    a[0, 8:] = 3
    a[1, 8:] = 0
    a[1, 8:, 8:] = 40
    b = np.full((2, 16, 16), np.nan, dtype="float32")
    b[0, :4] = 9
    pa = write_tif(tmp_path / "a.tif", a, (0, 0, 1, 1))
    pb = write_tif(tmp_path / "b.tif", b, (1, 0, 2, 1))

    assert calculate_source_ranges([pa, pb]) == [(3, 9), (0, 40)]
    assert calculate_source_ranges([pa, pb], bands=[2], nodata_vals=[0]) == [(40, 40)]
    assert calculate_source_ranges([pb], bands=[2]) == [(None, None)]


def test_rio_tiler_warnings_are_hidden(tmp_path):
    # Over 512 px without overviews, and z0 is below its native zoom range
    src = write_tif(tmp_path / "in.tif", np.ones((600, 600)), (-100, 0, -99, 1))
    # In a new process: pytest's own warning capture overrides the filters
    # that pdgraster installs at import
    script = f"""
import morecantile
from pdgraster import tile_from_rasters
tms = morecantile.tms.get("WGS1984Quad")
assert tile_from_rasters(
    [{str(src)!r}], {str(tmp_path / "t.tif")!r},
    bounds=tms.xy_bounds(morecantile.Tile(0, 0, 0)),
    crs=tms.rasterio_crs, shape=(256, 256),
)
"""

    result = subprocess.run(
        [sys.executable, "-W", "default", "-c", script],
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert "Overviews" not in result.stderr
    assert "minzoom" not in result.stderr


def test_cli_cuts_and_renders_a_tile(tmp_path):
    tile = morecantile.Tile(8, 3, 3)
    src = write_tif(tmp_path / "in.tif", quadrants(), WGS.xy_bounds(tile))
    left, bottom, right, top = WGS.xy_bounds(tile)
    bounds = {"left": left, "bottom": bottom, "right": right, "top": top}

    def run(*args):
        result = subprocess.run(
            [sys.executable, "-m", "pdgraster", *args],
            capture_output=True,
            cwd=tmp_path,
            text=True,
        )
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    [info] = run("describe-sources", str(src))
    assert info["count"] == 1
    assert run("calculate-source-ranges", str(src)) == [[0, 3]]
    tif = run(
        "tile-from-rasters",
        str(src),
        "t.tif",
        "--bounds",
        json.dumps(bounds),
        "--crs",
        "EPSG:4326",
        "--shape",
        "[256, 256]",
    )
    png = run(
        "render-geotiff-tile",
        tif,
        "t.png",
        "--band",
        "1",
        "--value-range",
        "[0, 3]",
        "--palette",
        '[["#000000", "#ffffff"], "#ffffff00"]',
    )
    assert rgba(tmp_path / png, 200, 200) == gray(3, 0, 3)
    assert rgba(tmp_path / png, 50, 200)[3] == 0


def test_valid_value_equal_to_another_sources_nodata_is_kept(tmp_path):
    # a's nodata is -9999; in b, -9999 is a real value
    tile = morecantile.Tile(8, 3, 3)
    left, bottom, right, top = WGS.xy_bounds(tile)
    mid = (left + right) / 2
    a = write_tif(tmp_path / "a.tif", np.full((16, 8), 1), (left, bottom, mid, top))
    b = write_tif(
        tmp_path / "b.tif",
        np.full((16, 8), NODATA),
        (mid, bottom, right, top),
        nodata=None,
    )

    tif = cut([a, b], tmp_path / "t.tif", tile)

    with rasterio.open(tif) as ds:
        assert np.isnan(ds.nodata)
        data = ds.read(1)
    assert (data[:, :128] == 1).all()
    assert (data[:, 128:] == NODATA).all()


def test_tile_that_becomes_empty_removes_old_outputs(tmp_path):
    tile = morecantile.Tile(8, 3, 3)
    src = write_tif(tmp_path / "in.tif", np.ones((8, 8)), WGS.xy_bounds(tile))
    tif = cut([src], tmp_path / "t.tif", tile)
    png = render(tif, tmp_path / "t.png")

    # The source now has no data in this tile
    write_tif(src, np.full((8, 8), NODATA), WGS.xy_bounds(tile))
    assert cut([src], tif, tile, overwrite=True) is None
    assert not tif.exists()

    tif = write_tif(tif, np.full((8, 8), NODATA), WGS.xy_bounds(tile))
    assert render(tif, png, overwrite=True) is None
    assert not png.exists()


def test_calculate_source_ranges_needs_a_nodata_value_per_band(tmp_path):
    src = write_tif(tmp_path / "in.tif", np.ones((3, 8, 8)), (0, 0, 1, 1))

    with pytest.raises(ValueError, match="nodata_vals"):
        calculate_source_ranges([src], nodata_vals=[0])


@pytest.mark.parametrize(
    "value_range", [(np.nan, 3), (0, np.inf), (-np.inf, None), ("a", 3)]
)
def test_render_rejects_non_finite_value_range(tmp_path, value_range):
    tile = morecantile.Tile(8, 3, 3)
    src = write_tif(tmp_path / "in.tif", np.ones((8, 8)), WGS.xy_bounds(tile))
    tif = cut([src], tmp_path / "t.tif", tile)

    with pytest.raises(ValueError, match="finite"):
        render(tif, tmp_path / "t.png", value_range=value_range)


@pytest.mark.parametrize(
    "value_range, values, color",
    [
        ((5, None), 1, 0),  # all below the given min: first color
        ((5, None), 5, 0),
        ((None, -5), 1, 255),  # all above the given max: last color
        ((None, -5), -5, 255),
    ],
)
def test_render_one_sided_range_past_the_data(tmp_path, value_range, values, color):
    tile = morecantile.Tile(8, 3, 3)
    src = write_tif(tmp_path / "in.tif", np.full((8, 8), values), WGS.xy_bounds(tile))
    tif = cut([src], tmp_path / "t.tif", tile)

    png = render(tif, tmp_path / "t.png", value_range=value_range)

    assert rgba(png, 128, 128) == tuple(int(c) for c in GRAY.rgba_list[color])


def test_render_one_sided_range_within_the_data(tmp_path):
    tile = morecantile.Tile(8, 3, 3)
    data = np.tile(np.linspace(4.5, 9, 8, dtype="float32"), (8, 1))
    src = write_tif(tmp_path / "in.tif", data, WGS.xy_bounds(tile))
    tif = cut([src], tmp_path / "t.tif", tile)

    png = render(tif, tmp_path / "t.png", value_range=(None, 5))

    # the min comes from the tile (4.5), not from max - 1
    assert rgba(png, 128, 0) == gray(0, 0, 1)


def test_render_rejects_min_above_max(tmp_path):
    tile = morecantile.Tile(8, 3, 3)
    src = write_tif(tmp_path / "in.tif", np.ones((8, 8)), WGS.xy_bounds(tile))
    tif = cut([src], tmp_path / "t.tif", tile)
    png = render(tif, tmp_path / "t.png")

    # also when the output exists already
    with pytest.raises(ValueError, match="greater than max"):
        render(tif, png, value_range=(10, 0))


@pytest.mark.parametrize(
    "dtype, value, out_dtype",
    [
        ("int16", 12345, "float32"),
        ("uint8", 200, "float32"),
        ("int32", 2**24 + 1, "float64"),
        ("float64", 1e300, "float64"),
    ],
)
def test_tile_dtype_keeps_source_values(tmp_path, dtype, value, out_dtype):
    tile = morecantile.Tile(8, 3, 3)
    path = tmp_path / "in.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=8,
        width=8,
        count=1,
        dtype=dtype,
        crs="EPSG:4326",
        transform=from_bounds(*WGS.xy_bounds(tile), 8, 8),
    ) as dst:
        dst.write(np.full((1, 8, 8), value, dtype=dtype))

    tif = cut([path], tmp_path / "t.tif", tile)

    with rasterio.open(tif) as ds:
        assert ds.dtypes == (out_dtype,)
        assert (ds.read(1) == value).all()


def test_tile_keeps_band_descriptions(tmp_path):
    tile = morecantile.Tile(8, 3, 3)
    src = write_tif(tmp_path / "in.tif", np.ones((2, 8, 8)), WGS.xy_bounds(tile))
    with rasterio.open(src, "r+") as ds:
        ds.set_band_description(1, "thickness")

    tif = cut([src], tmp_path / "t.tif", tile)

    with rasterio.open(tif) as ds:
        assert ds.descriptions == ("thickness", None)


def test_calculate_source_ranges_reports_missing_band(tmp_path):
    one = write_tif(tmp_path / "one.tif", np.ones((8, 8)), (0, 0, 1, 1))
    two = write_tif(tmp_path / "two.tif", np.ones((2, 8, 8)), (1, 0, 2, 1))

    with pytest.raises(ValueError, match="has no band 2"):
        calculate_source_ranges([two, one], bands=[2])


def test_render_checks_arguments_when_output_exists(tmp_path):
    tile = morecantile.Tile(8, 3, 3)
    src = write_tif(tmp_path / "in.tif", np.ones((8, 8)), WGS.xy_bounds(tile))
    tif = cut([src], tmp_path / "t.tif", tile)
    png = render(tif, tmp_path / "t.png")

    with pytest.raises(ValueError, match="Invalid band"):
        render(tif, png, band=2)
    with pytest.raises(ValueError, match="finite"):
        render(tif, png, value_range=(0, np.nan))


def test_internal_mask_is_nodata(tmp_path):
    tile = morecantile.Tile(8, 3, 3)
    src = write_tif(
        tmp_path / "in.tif", np.full((8, 8), 2), WGS.xy_bounds(tile), nodata=None
    )
    tif = cut([src], tmp_path / "t.tif", tile)
    mask = np.full((256, 256), 255, dtype="uint8")
    mask[:128] = 0
    with rasterio.open(tif, "r+") as ds:
        ds.nodata = None
        ds.write_mask(mask)

    png = render(tif, tmp_path / "t.png")

    assert rgba(png, 64, 128)[3] == 0
    assert rgba(png, 192, 128) == gray(2, 0, 3)
    with rasterio.open(tif, "r+") as ds:
        ds.write_mask(np.zeros((256, 256), dtype="uint8"))
    assert render(tif, tmp_path / "t.png", overwrite=True) is None


def test_real_value_at_float32_min_is_not_nodata(tmp_path):
    tile = morecantile.Tile(8, 3, 3)
    low = float(np.finfo(np.float32).min)
    src = write_tif(tmp_path / "in.tif", np.full((8, 8), low), WGS.xy_bounds(tile))
    tif = cut([src], tmp_path / "t.tif", tile)

    png = render(tif, tmp_path / "t.png", value_range=(None, 0))

    assert rgba(png, 128, 128) == tuple(int(c) for c in GRAY.rgba_list[0])


def test_one_sided_range_past_huge_values(tmp_path):
    tile = morecantile.Tile(8, 3, 3)
    value = 2.0**60
    src = write_tif(tmp_path / "in.tif", np.full((8, 8), value), WGS.xy_bounds(tile))
    tif = cut([src], tmp_path / "t.tif", tile)

    # all pixels at the given max: last color, not the middle one
    png = render(tif, tmp_path / "t.png", value_range=(None, value))
    assert rgba(png, 128, 128) == tuple(int(c) for c in GRAY.rgba_list[255])
    png = render(tif, tmp_path / "t.png", value_range=(value, None), overwrite=True)
    assert rgba(png, 128, 128) == tuple(int(c) for c in GRAY.rgba_list[0])


def test_tile_bounds_must_not_cross_antimeridian(tmp_path):
    src = write_tif(tmp_path / "in.tif", np.ones((8, 8)), (170, 0, 180, 10))

    with pytest.raises(ValueError, match="antimeridian"):
        tile_from_rasters(
            [src],
            tmp_path / "t.tif",
            bounds=(170, 0, -170, 10),
            crs="EPSG:4326",
            shape=(8, 8),
        )


def test_tile_checks_arguments_when_output_exists(tmp_path):
    tile = morecantile.Tile(8, 3, 3)
    src = write_tif(tmp_path / "in.tif", np.ones((8, 8)), WGS.xy_bounds(tile))
    tif = cut([src], tmp_path / "t.tif", tile)

    with pytest.raises(ValueError, match="pixel_selection"):
        cut([src], tif, tile, pixel_selection="frist")
    with pytest.raises(ValueError, match="source_paths"):
        cut([], tif, tile)


def test_cli_prints_strict_json_for_nan_nodata(tmp_path):
    src = write_tif(tmp_path / "in.tif", np.ones((8, 8)), (0, 0, 1, 1), nodata=np.nan)

    result = subprocess.run(
        [sys.executable, "-m", "pdgraster", "describe-sources", str(src)],
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert "NaN" not in result.stdout
    [info] = json.loads(result.stdout)
    assert info["nodata"] is None
