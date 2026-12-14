"""Operations for tiling existing GeoTIFFs into GeoTIFF and web tiles.

These are the GeoTIFF-input counterparts of ``rasterize_tile`` and
``render_web_tile``: ``tile_from_rasters`` cuts one tile out of a set of
source GeoTIFFs (in any CRS, overlapping or not) and writes it as a
float GeoTIFF (with NaN as nodata by default), and
``render_geotiff_tile`` styles one band of such a tile as a PNG. Every zoom level is read directly from the sources, so no
parent tiles need to be composed. ``describe_sources`` and
``calculate_source_ranges`` provide what a caller needs to plan the
tiles and choose one color stretch for all of them.

Nodata handling here is stricter than in ``WebImage``/``render_web_tile``
(which are unchanged): NaN and infinite values are always nodata, and
nodata values are compared in the raster's own precision, so values that
float32 can't represent exactly (e.g. -9999.9) still match.
"""

import math
import warnings
from pathlib import Path

import numpy as np
import rasterio
from PIL import Image
from rasterio.crs import CRS
from rasterio.enums import Resampling
from rasterio.transform import from_bounds
from rasterio.warp import transform_bounds
from rio_tiler.errors import (
    EmptyMosaicError,
    NoOverviewWarning,
    PointOutsideBounds,
    TileOutsideBounds,
)
from rio_tiler.io import Reader
from rio_tiler.mosaic import mosaic_reader
from rio_tiler.mosaic.methods import PixelSelectionMethod

from .operations import _produce, _valid_image, _valid_raster
from .Palette import Palette
from .WebImage import WebImage

# Default max dimension of the decimated reads used to compute value ranges
RANGE_SAMPLE_SIZE = 1024


# Hide rio-tiler's overview and zoom warnings. They are expected here:
# sources are opened once per tile, and low zoom levels are read directly
# from them; ``describe_sources`` reports missing overviews instead. The
# filters are installed once, at import, because changing them per call
# (warnings.catch_warnings) isn't thread-safe. They only match rio-tiler.
warnings.filterwarnings("ignore", category=NoOverviewWarning, module=r"rio_tiler(\.|$)")
# By message: ZoomOutsideNativeRangeWarning isn't in all rio-tiler versions
warnings.filterwarnings(
    "ignore", message=r".*below the dataset minzoom", module=r"rio_tiler(\.|$)"
)


def nodata_mask(data, *nodata_vals):
    """Mask pixels that are NaN, infinite, or equal to a nodata value.

    Parameters
    ----------
    data : numpy.ndarray
        Pixel values.
    *nodata_vals : float or None
        Values to treat as nodata; None values are ignored. Each is
        compared in the data's own precision, so that e.g. -9999.9
        matches the nearest float32 stored in a float32 raster.

    Returns
    -------
    numpy.ndarray of bool
        True where a pixel is nodata.
    """
    mask = ~np.isfinite(data)
    for val in nodata_vals:
        if val is None:
            continue
        if np.issubdtype(data.dtype, np.floating):
            val = data.dtype.type(val)
        mask = mask | (data == val)
    return mask


def _band_names(dataset):
    """Band names from GeoTIFF tags/descriptions, falling back to band_<i>."""
    names = []
    for b in range(1, dataset.count + 1):
        tags = dataset.tags(b)
        desc = dataset.descriptions[b - 1]
        names.append(tags.get("NAME") or tags.get("BANDNAME") or desc or f"band_{b}")
    return names


def describe_sources(source_paths, crs="EPSG:4326"):
    """Summarize source GeoTIFFs for planning which tiles to create.

    Parameters
    ----------
    source_paths : list of str or pathlib.Path
        Source GeoTIFFs; each must have a CRS, and all must have the same
        number of bands.
    crs : str or rasterio.crs.CRS, optional
        CRS to report bounds in (e.g. a tile matrix set's geographic CRS).

    Returns
    -------
    list of dict
        One dict per source with ``path``, ``bounds`` (west, south, east,
        north in ``crs``; for a geographic ``crs``, west > east when the
        source crosses the antimeridian), ``count``, ``nodata``, ``band_names`` and
        ``has_overviews`` (False only for sources larger than 512 pixels
        on both sides that have no overviews).
    """
    paths = [Path(p) for p in source_paths]
    if not paths:
        raise ValueError("source_paths must not be empty")
    crs = CRS.from_user_input(crs)
    sources = []
    for path in paths:
        with rasterio.open(path) as src:
            if src.crs is None:
                raise ValueError(f"GeoTIFF has no CRS: {path}")
            if sources and src.count != sources[0]["count"]:
                raise ValueError(
                    f"All GeoTIFFs must have the same number of bands; {path} has "
                    f"{src.count}, expected {sources[0]['count']}"
                )
            sources.append(
                {
                    "path": str(path),
                    "bounds": tuple(
                        transform_bounds(src.crs, crs, *src.bounds, densify_pts=21)
                    ),
                    "count": src.count,
                    "nodata": src.nodata,
                    "band_names": _band_names(src),
                    "has_overviews": bool(
                        min(src.width, src.height) <= 512 or src.overviews(1)
                    ),
                }
            )
    return sources


def calculate_source_ranges(
    source_paths, *, bands=None, nodata_vals=None, sample_size=RANGE_SAMPLE_SIZE
):
    """Approximate per-band (min, max) across source GeoTIFFs.

    Each source is read decimated (largest side at most ``sample_size``
    pixels, nearest neighbour), ignoring its nodata/mask, NaN, infinite
    values, and ``nodata_vals``. Unlike ``calculate_ranges``, sources are
    not read in full, so very sparse values may be missed.

    Parameters
    ----------
    source_paths : list of str or pathlib.Path
        Source GeoTIFFs.
    bands : list of int, optional
        1-based bands to compute; defaults to all bands of the first source.
    nodata_vals : list, optional
        Extra value to ignore for each band in ``bands`` (None for none).
    sample_size : int, optional
        Max dimension of the decimated read.

    Returns
    -------
    list of tuple
        ``(min, max)`` per band in ``bands``, or ``(None, None)`` for a
        band with no valid pixels.
    """
    paths = [Path(p) for p in source_paths]
    if not paths:
        raise ValueError("source_paths must not be empty")
    if bands is None:
        with rasterio.open(paths[0]) as src:
            bands = list(range(1, src.count + 1))
    if nodata_vals is None:
        nodata_vals = [None] * len(bands)
    if len(nodata_vals) != len(bands):
        raise ValueError(
            f"nodata_vals has {len(nodata_vals)} values for {len(bands)} bands"
        )
    ranges = []
    for bidx, exclude in zip(bands, nodata_vals):
        mins, maxs = [], []
        for path in paths:
            with rasterio.open(path) as src:
                if bidx > src.count:
                    raise ValueError(f"{path} has no band {bidx}")
                scale = max(1.0, max(src.width, src.height) / sample_size)
                shape = (
                    max(1, int(src.height / scale)),
                    max(1, int(src.width / scale)),
                )
                data = src.read(
                    bidx, out_shape=shape, masked=True, resampling=Resampling.nearest
                )
            data = np.ma.masked_where(nodata_mask(data.data, exclude), data)
            if data.count():
                mins.append(float(data.min()))
                maxs.append(float(data.max()))
        ranges.append((min(mins), max(maxs)) if mins else (None, None))
    return ranges


def _pixel_selection(name):
    """Resolve a pixel selection name (e.g. "first") to a rio-tiler method.

    Only names are accepted: the method class is instantiated for each
    tile, so no state is carried from one tile to the next.
    """
    try:
        return PixelSelectionMethod[name].value
    except KeyError:
        names = [m.name for m in PixelSelectionMethod]
        raise ValueError(f"pixel_selection must be one of {names}") from None


def _bbox(bounds):
    if isinstance(bounds, dict):
        return (bounds["left"], bounds["bottom"], bounds["right"], bounds["top"])
    return tuple(bounds)


def tile_from_rasters(
    source_paths,
    output_path,
    *,
    bounds,
    crs,
    shape=(256, 256),
    nodata=None,
    source_nodata=None,
    pixel_selection="first",
    overwrite=False,
):
    """Cut one tile from source GeoTIFFs and write it as a float GeoTIFF.

    The sources are reprojected into the tile and mosaicked: where they
    overlap, ``pixel_selection`` picks the value (by default, the first
    source in order with a valid pixel). Nothing is written when no
    source has valid data in the tile.

    Parameters
    ----------
    source_paths : list of str or pathlib.Path
        Source GeoTIFFs, in priority order; all must have the same bands.
        Every source is opened and read for the tile, so pass only the
        sources that intersect it.
    output_path : str or pathlib.Path
        Destination GeoTIFF; it has all bands of the sources, with the
        first source's band descriptions. It is float32, or float64 when
        the sources' values don't fit float32 exactly (e.g. float64 or
        32-bit integer sources).
    bounds : dict or sequence
        Tile bounds in ``crs``: a dict with ``left``, ``right``,
        ``bottom``, ``top`` keys, or (left, bottom, right, top). Left must
        be less than right, so a tile can't cross the antimeridian.
    crs : str or rasterio.crs.CRS
        CRS of the tile.
    shape : tuple of int, optional
        Output ``(height, width)`` in pixels. Defaults to (256, 256).
    nodata : float, optional
        Nodata value of the output. Defaults to NaN, which can't collide
        with a valid value of any source.
    source_nodata : float or list, optional
        Values that are nodata in every source, besides each source's own
        nodata value and mask: one value for all bands, or one per band
        (None for none). They, and NaN/inf, are masked before the sources
        are mosaicked, so they don't hide valid data in a later source.
    pixel_selection : str, optional
        How to choose a value where sources overlap: a rio-tiler
        ``PixelSelectionMethod`` name such as "first" or "highest".
    overwrite : bool, optional
        Rewrite even when the destination is already a valid raster.

    Returns
    -------
    pathlib.Path or None
        Path to the written (or skipped, still valid) raster file, or
        None if the tile has no valid data (any existing file at
        ``output_path`` is then removed, so outdated tiles don't remain).
    """
    output_path = Path(output_path)
    # Check arguments even when the output exists, so bad config isn't hidden
    paths = [str(p) for p in source_paths]
    if not paths:
        raise ValueError("source_paths must not be empty")
    crs = CRS.from_user_input(crs)
    bbox = _bbox(bounds)
    if not (bbox[0] < bbox[2] and bbox[1] < bbox[3]):
        raise ValueError(
            f"bounds must have left < right and bottom < top: {bounds} "
            "(split tiles that cross the antimeridian)"
        )
    height, width = (int(v) for v in shape)
    if height < 1 or width < 1:
        raise ValueError(f"shape must be positive: {shape}")
    pixel_selection = _pixel_selection(pixel_selection)
    if source_nodata is not None and not isinstance(source_nodata, (list, tuple)):
        source_nodata = [source_nodata]
    if not overwrite and _valid_raster(output_path):
        return output_path
    if nodata is None:
        nodata = math.nan
    with rasterio.open(paths[0]) as src:
        descriptions = src.descriptions

    def read(asset, *args, **kwargs):
        with Reader(asset) as src:
            img = src.part(
                bbox,
                dst_crs=crs,
                bounds_crs=crs,
                height=height,
                width=width,
                max_size=None,
                **kwargs,
            )
        # Mask NaN/inf (and the configured nodata) so later sources can
        # fill those pixels
        arr = img.array
        vals = source_nodata or [None]
        if len(vals) == 1:
            vals = vals * arr.shape[0]
        mask = np.ma.getmaskarray(arr).copy()
        for b, val in zip(range(arr.shape[0]), vals, strict=True):
            mask[b] |= nodata_mask(arr.data[b], val)
        arr.mask = mask
        return img

    try:
        img, _ = mosaic_reader(paths, read, pixel_selection=pixel_selection)
    except (TileOutsideBounds, PointOutsideBounds, EmptyMosaicError):
        output_path.unlink(missing_ok=True)
        return None

    # float32 unless that would round or overflow the source values
    dtype = np.result_type(np.float32, img.array.dtype)
    arr = np.ma.masked_invalid(img.array.astype(dtype))
    invalid = np.ma.getmaskarray(arr)
    if invalid.all():
        output_path.unlink(missing_ok=True)
        return None
    data = np.where(invalid, nodata, arr.data).astype(dtype)

    def produce(temp):
        profile = {
            "driver": "GTiff",
            "height": height,
            "width": width,
            "count": data.shape[0],
            "dtype": dtype.name,
            "crs": crs,
            "transform": from_bounds(*bbox, width, height),
            "nodata": nodata,
        }
        with rasterio.open(temp, "w", **profile) as dst:
            dst.write(data)
            for i, description in enumerate(descriptions, start=1):
                if description:
                    dst.set_band_description(i, description)

    return _produce(output_path, True, _valid_raster, produce)


def _is_finite_number(value):
    try:
        return math.isfinite(value)
    except TypeError:
        return False


def _as_palette(palette):
    if isinstance(palette, Palette):
        return palette
    if isinstance(palette, dict):
        return Palette(palette["colors"], palette.get("nodata_color"))
    return Palette(*palette)


def render_geotiff_tile(
    input_path, output_path, *, band, value_range, palette, nodata=None, overwrite=False
):
    """Style one band of a GeoTIFF tile as a PNG, with strict nodata handling.

    Pixels that are NaN, infinite, masked by the file (its nodata value or
    an internal mask or alpha band), or equal to ``nodata`` get the
    palette's nodata color. Nothing is written
    when every pixel of the band is nodata.

    Parameters
    ----------
    input_path : str or pathlib.Path
        Source GeoTIFF (e.g. from ``tile_from_rasters``).
    output_path : str or pathlib.Path
        Destination image file.
    band : int
        1-based band index to render.
    value_range : pair or dict
        ``(min, max)`` mapped to the first and last palette colors, or a
        dict with ``min``/``max`` keys. Both ends must be finite numbers,
        with min <= max. Use the same range for every tile of a layer
        (``calculate_source_ranges`` gives the data's range).
    palette : Palette, dict, or sequence
        Style for values; dicts take ``colors`` plus optional ``nodata_color``.
    nodata : float, optional
        Another value to treat as nodata, besides the file's own.
    overwrite : bool, optional
        Rewrite even when the destination is already a valid image.

    Returns
    -------
    pathlib.Path or None
        Path to the written (or skipped, still valid) image file, or None
        if the band has no valid pixels (any existing file at
        ``output_path`` is then removed, so outdated tiles don't remain).
    """
    output_path = Path(output_path)
    # Check arguments even when the output exists, so bad config isn't hidden
    if isinstance(value_range, dict):
        lo, hi = value_range.get("min"), value_range.get("max")
    else:
        lo, hi = value_range
    if not (_is_finite_number(lo) and _is_finite_number(hi)):
        raise ValueError(f"value_range needs two finite ends: {value_range}")
    if lo > hi:
        raise ValueError(f"value_range min ({lo}) is greater than max ({hi})")
    with rasterio.open(input_path) as src:
        if band < 1 or band > src.count:
            raise ValueError(f"Invalid band: {band}")
        if not overwrite and _valid_image(output_path):
            return output_path
        data = src.read(band)
        file_nodata = src.nodatavals[band - 1]
        file_mask = src.read_masks(band) == 0
    mask = file_mask | nodata_mask(data, file_nodata, nodata)
    if mask.all():
        output_path.unlink(missing_ok=True)
        return None

    # WebImage gives NaN pixels the nodata color
    image = np.where(mask, np.nan, data.astype("float64"))
    style = _as_palette(palette)

    def produce(temp):
        WebImage(image, style, lo, hi).save(str(temp))
        with Image.open(temp) as img:
            img.load()

    return _produce(output_path, True, _valid_image, produce)
