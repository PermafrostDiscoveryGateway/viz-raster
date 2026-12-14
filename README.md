# Viz-raster: raster data processing for geospatial visualization

- **Authors**:Robyn Thiessen-Bock; Juliet Cohen; Matthew B. Jones; Kastan Day; Lauren Walker; Rushiraj Nenuji; Alyona Kosobokova
- **DOI**: [10.18739/A2RF5KJ0K](https://ezid.cdlib.org/id/doi:10.18739/A2RF5KJ0K)
- **License**: [Apache 2](https://opensource.org/license/apache-2-0/)
- [Package source code on GitHub](https://github.com/PermafrostDiscoveryGateway/viz-raster)
- [Submit bugs and feature requests](https://github.com/PermafrostDiscoveryGateway/viz-raster/issues/new)

Converts pre-tiled vector input supplied by the PDG workflow into a series of
GeoTIFFs and web-ready image tiles at a range of zoom levels.
View the content under `example` to see the type of output produced. Most parts
of the process are configurable, including the methods used to summarize vector
data into rasters, the color palette, and the size of the tiles. See the
documentation in `ConfigManager.py` for more details.

![PDG raster summary](docs/images/raster_tldr.png)

## Citation

Cite this software as:

> Robyn Thiessen-Bock, Juliet Cohen, Matt Jones, Lauren Walker, Rushiraj Nenuji, Alyona Kosobokova. 2026. Viz-raster: raster data processing for geospatial visualization (version 1.1.0). Arctic Data Center. doi:10.18739/A2RF5KJ0K

## Install

Requires Python version `3.11` or `3.12` and `libspatialindex` or `libspatialindex-dev`

### Prerequisites

1. Follow the instructions to install [`libspatialindex`](https://libspatialindex.org/en/latest/) or [`libspatialindex-dev`](https://packages.ubuntu.com/bionic/libspatialindex-dev)
2. Make sure that Python version 3.11 or 3.12 is installed (try `which python3.11` or `which python3.12`).

### Installation Options

#### Option 1: Using uv (recommended)

Install `pdgraster` from GitHub repo using uv:

```bash
# Install the package
uv pip install git+https://github.com/PermafrostDiscoveryGateway/viz-raster.git

# Or install with development dependencies
uv pip install "git+https://github.com/PermafrostDiscoveryGateway/viz-raster.git[dev]"
```

#### Option 2: Using pip

Install `pdgraster` from GitHub repo using pip:

```bash
# Install the package
pip install git+https://github.com/PermafrostDiscoveryGateway/viz-raster.git

# Or install with development dependencies
pip install "git+https://github.com/PermafrostDiscoveryGateway/viz-raster.git[dev]"
```

#### Option 3: Using a virtual environment

If you prefer to use a virtual environment:

```bash
# Create and activate a virtual environment
python3.11 -m venv venv  # Or use python3.12
source venv/bin/activate  # On macOS/Linux
# or
venv\Scripts\activate     # On Windows

# Install with uv
uv pip install git+https://github.com/PermafrostDiscoveryGateway/viz-raster.git

# Or install with pip
pip install git+https://github.com/PermafrostDiscoveryGateway/viz-raster.git

# To deactivate the virtual environment when done
deactivate
```

#### For Development

If you're developing this package, clone the repository and install in editable mode:

```bash
# Clone the repository
git clone https://github.com/PermafrostDiscoveryGateway/viz-raster.git
cd viz-raster

# Option 1: Using uv to create and manage virtual environment
uv venv
source .venv/bin/activate
uv pip install -e ".[dev]"

# Option 2: Using uv with custom virtual environment
python3.11 -m venv venv  # Or use python3.12
source venv/bin/activate
uv pip install -e ".[dev]"

# Option 3: Using pip with virtual environment
python3.11 -m venv venv  # Or use python3.12
source venv/bin/activate
pip install -e ".[dev]"

# Option 4: Direct installation with uv (creates managed environment)
uv pip install -e ".[dev]"

# Option 5: Direct installation with pip
pip install -e ".[dev]"
```

The development dependencies include:
- `pytest >= 7` - for running tests
- `black >= 24.1.1` - for code formatting
- `pre-commit >= 3.5.0` - for pre-commit hooks


## Raster data processing for the PDG tiling pipeline

This repository contains code that converts pre-tiled vector input supplied by the [Permafrost Discovery Gateway](https://permafrost.arcticdata.io/) (PDG) workflow into a series of GeoTIFFs and web-ready image tiles at a range of zoom levels. The rasterization process:

1. Takes staged vector tiles as input
2. Converts vector data to raster format using configurable summarization methods
3. Applies color palettes and styling
4. Generates web-ready image tiles at multiple zoom levels
5. Outputs both GeoTIFF files and image tiles suitable for web visualization

The process is highly configurable, allowing customization of:
- Summarization methods for converting vector data to rasters
- Color palettes and styling options
- Tile sizes and zoom level ranges
- Output formats and quality settings

## Operations

Each function writes through a temporary sibling file, validates it by
re-reading, then renames it into place. `overwrite=False` (the default)
reuses existing valid output; `overwrite=True` regenerates it.

```python
from pdgraster import (
    calculate_ranges,
    compose_parent,
    rasterize_tile,
    render_web_tile,
)

rasterize_tile("tile.gpkg", "tile.tif", bounds={...}, shape=(256, 256),
               centroid_properties=None, statistics=[...])
compose_parent(["a.tif"], "parent.tif", bounds={...}, shape=(256, 256),
               resampling="nearest")
calculate_ranges(["a.tif", "b.tif"])  # [(min, max), ...] per band
render_web_tile("tile.tif", "tile.png", band=1, value_range=(0, 9),
                palette=(["#000000", "#ffffff"], "#00000000"), nodata=None)
```

### Tiling existing GeoTIFFs

These operations make tiles from GeoTIFFs instead of vectors. Every zoom
level is read directly from the sources, which can be in any CRS and can
overlap (by default the first source with a valid pixel wins) or leave gaps.

```python
from pdgraster import (
    calculate_source_ranges,
    describe_sources,
    render_geotiff_tile,
    tile_from_rasters,
)

describe_sources(["a.tif", "b.tif"])  # bounds, band count, nodata, ... per source
calculate_source_ranges(["a.tif", "b.tif"])  # approximate [(min, max), ...] per band
tile_from_rasters(["a.tif", "b.tif"], "tile.tif", bounds={...},
                  crs="EPSG:4326")  # 256x256 by default; None if the tile has no data
render_geotiff_tile("tile.tif", "tile.png", band=1, value_range=(0, 9),
                    palette=(["#000000", "#ffffff"], "#00000000"), nodata=None)
```

`tile_from_rasters` writes all bands as float32 (float64 when the sources
need it to keep their values), with NaN as nodata unless `nodata` is given.
`source_nodata` gives values (one, or one per band) that mark no data in the
sources besides their own nodata value; they are masked before overlapping
sources are combined, so they don't hide data in a later source. `render_geotiff_tile` makes pixels transparent when
they are NaN, equal the file's nodata value, or equal `nodata`, comparing in
float32 so that values such as -9999.9 match. Both return None when there is
no valid data, and remove any existing output file so that outdated tiles
don't remain.

Direct subcommands are also available:

```bash
python -m pdgraster calculate-ranges a.tif b.tif
python -m pdgraster render-web-tile tile.tif tile.png --band 1 \
  --value-range '[0, 9]' --palette '[["#000000", "#ffffff"], "#00000000"]' \
  --nodata null
python -m pdgraster describe-sources a.tif b.tif
python -m pdgraster calculate-source-ranges a.tif b.tif
python -m pdgraster tile-from-rasters a.tif b.tif tile.tif \
  --bounds '{"left": -180, "bottom": -90, "right": 0, "top": 90}' \
  --crs EPSG:4326
python -m pdgraster render-geotiff-tile tile.tif tile.png --band 1 \
  --value-range '[0, 9]' --palette '[["#000000", "#ffffff"], "#00000000"]'
```

## Development

Build and test using standard Python tools.

- To test, run `pytest` from the root of the package directory
- To format code, run `black .`
- VS Code configuration is setup to configure tests as well

## License

```
Copyright [2013] [Regents of the University of California]

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
```
