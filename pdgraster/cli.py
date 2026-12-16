"""Thin direct subcommands over the pdgraster operations."""

import argparse
import json
import math

from .operations import (
    calculate_ranges,
    compose_parent,
    rasterize_tile,
    render_web_tile,
)
from .geotiff_tiles import (
    calculate_source_ranges,
    describe_sources,
    render_geotiff_tile,
    tile_from_rasters,
)


def _json(text):
    """Parse a CLI JSON argument into Python data.

    Parameters
    ----------
    text : str
        JSON-encoded argument value.

    Returns
    -------
    object
        The decoded Python value.
    """
    return json.loads(text)


def _parser():
    """Build the CLI parser with one subcommand per operation.

    Returns
    -------
    argparse.ArgumentParser
        Parser with the calculate-ranges, rasterize-tile, compose-parent,
        render-web-tile, describe-sources, calculate-source-ranges,
        tile-from-rasters, and render-geotiff-tile subcommands.
    """
    parser = argparse.ArgumentParser(description="Run a pdgraster operation")
    subs = parser.add_subparsers(dest="operation", required=True)

    ranges = subs.add_parser("calculate-ranges")
    ranges.add_argument("raster_paths", nargs="+")

    tile = subs.add_parser("rasterize-tile")
    tile.add_argument("input_path")
    tile.add_argument("output_path")
    tile.add_argument("--bounds", required=True, type=_json)
    tile.add_argument("--shape", required=True, type=_json)
    tile.add_argument("--centroid-properties", default=None, type=_json)
    tile.add_argument("--statistics", required=True, type=_json)
    tile.add_argument("--overwrite", action="store_true")

    parent = subs.add_parser("compose-parent")
    parent.add_argument("child_paths", nargs="+")
    parent.add_argument("output_path")
    parent.add_argument("--bounds", required=True, type=_json)
    parent.add_argument("--shape", required=True, type=_json)
    parent.add_argument("--resampling", required=True)
    parent.add_argument("--overwrite", action="store_true")

    web = subs.add_parser("render-web-tile")
    web.add_argument("input_path")
    web.add_argument("output_path")
    web.add_argument("--band", required=True, type=int)
    web.add_argument("--value-range", required=True, type=_json)
    web.add_argument("--palette", required=True, type=_json)
    web.add_argument("--nodata", default=None, type=_json)
    web.add_argument("--overwrite", action="store_true")

    describe = subs.add_parser("describe-sources")
    describe.add_argument("source_paths", nargs="+")
    describe.add_argument("--crs", default="EPSG:4326")

    src_ranges = subs.add_parser("calculate-source-ranges")
    src_ranges.add_argument("source_paths", nargs="+")
    src_ranges.add_argument("--bands", default=None, type=_json)
    src_ranges.add_argument("--nodata-vals", default=None, type=_json)

    cut = subs.add_parser("tile-from-rasters")
    cut.add_argument("source_paths", nargs="+")
    cut.add_argument("output_path")
    cut.add_argument("--bounds", required=True, type=_json)
    cut.add_argument("--crs", required=True)
    cut.add_argument("--shape", default=[256, 256], type=_json)
    cut.add_argument("--nodata", default=None, type=_json)
    cut.add_argument("--source-nodata", default=None, type=_json)
    cut.add_argument("--pixel-selection", default="first")
    cut.add_argument("--overwrite", action="store_true")

    geo_web = subs.add_parser("render-geotiff-tile")
    geo_web.add_argument("input_path")
    geo_web.add_argument("output_path")
    geo_web.add_argument("--band", required=True, type=int)
    geo_web.add_argument("--value-range", required=True, type=_json)
    geo_web.add_argument("--palette", required=True, type=_json)
    geo_web.add_argument("--nodata", default=None, type=_json)
    geo_web.add_argument("--overwrite", action="store_true")
    return parser


def _dispatch(args):
    """Run the operation selected by parsed CLI args.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed arguments whose ``operation`` selects the subcommand and
        whose remaining fields map to that operation.

    Returns
    -------
    object
        The selected operation's result (output path, band ranges, or
        source summaries).
    """
    if args.operation == "rasterize-tile":
        return rasterize_tile(
            args.input_path,
            args.output_path,
            bounds=args.bounds,
            shape=tuple(args.shape),
            centroid_properties=args.centroid_properties,
            statistics=args.statistics,
            overwrite=args.overwrite,
        )
    if args.operation == "compose-parent":
        return compose_parent(
            args.child_paths,
            args.output_path,
            bounds=args.bounds,
            shape=tuple(args.shape),
            resampling=args.resampling,
            overwrite=args.overwrite,
        )
    if args.operation == "calculate-ranges":
        return calculate_ranges(args.raster_paths)
    if args.operation == "describe-sources":
        return describe_sources(args.source_paths, crs=args.crs)
    if args.operation == "calculate-source-ranges":
        return calculate_source_ranges(
            args.source_paths, bands=args.bands, nodata_vals=args.nodata_vals
        )
    if args.operation == "tile-from-rasters":
        return tile_from_rasters(
            args.source_paths,
            args.output_path,
            bounds=args.bounds,
            crs=args.crs,
            shape=tuple(args.shape),
            nodata=args.nodata,
            source_nodata=args.source_nodata,
            pixel_selection=args.pixel_selection,
            overwrite=args.overwrite,
        )
    if args.operation == "render-geotiff-tile":
        return render_geotiff_tile(
            args.input_path,
            args.output_path,
            band=args.band,
            value_range=args.value_range,
            palette=args.palette,
            nodata=args.nodata,
            overwrite=args.overwrite,
        )
    return render_web_tile(
        args.input_path,
        args.output_path,
        band=args.band,
        value_range=args.value_range,
        palette=args.palette,
        nodata=args.nodata,
        overwrite=args.overwrite,
    )


def main(argv=None):
    """Parse args, run one operation, and print its result as JSON.

    Parameters
    ----------
    argv : list of str, optional
        Argument list (defaults to ``sys.argv``).

    Returns
    -------
    int
        0 on success.
    """
    result = _dispatch(_parser().parse_args(argv))
    print(json.dumps(_json_safe(result), default=str, allow_nan=False))
    return 0


def _json_safe(value):
    """Replace NaN and infinite floats with None, which JSON can represent."""
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value
