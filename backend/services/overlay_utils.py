"""Shared GIS grid alignment and Leaflet Web Mercator PNG overlay utilities."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import numpy as np
import rasterio
from PIL import Image
from pyproj import Transformer
from rasterio.warp import Resampling, calculate_default_transform, reproject


def export_utm_array_as_leaflet_png(
    array_utm: np.ndarray,
    utm_transform: rasterio.Affine,
    utm_epsg: int,
    rgba_mapper: Callable[[np.ndarray], np.ndarray],
    out_png_path: Path,
    resampling: Resampling = Resampling.nearest,
    src_nodata: float | int | None = None,
) -> dict:
    """Reproject a 2D UTM array to EPSG:3857 RGBA PNG and return Leaflet bounds."""
    height, width = array_utm.shape
    src_crs = f"EPSG:{utm_epsg}"
    dst_crs = "EPSG:3857"

    bounds_utm = rasterio.transform.array_bounds(height, width, utm_transform)
    dst_transform, dst_width, dst_height = calculate_default_transform(
        src_crs, dst_crs, width, height, *bounds_utm
    )

    dst_nodata = 0 if np.issubdtype(array_utm.dtype, np.integer) else np.nan
    if src_nodata is not None:
        dst_nodata = src_nodata

    dst_arr = np.full((dst_height, dst_width), dst_nodata, dtype=array_utm.dtype)
    reproject(
        source=array_utm,
        destination=dst_arr,
        src_transform=utm_transform,
        src_crs=src_crs,
        dst_transform=dst_transform,
        dst_crs=dst_crs,
        src_nodata=src_nodata,
        dst_nodata=dst_nodata,
        resampling=resampling,
    )

    rgba = rgba_mapper(dst_arr)
    out_png_path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgba, mode="RGBA").save(out_png_path, format="PNG", compress_level=2)

    # Convert EPSG:3857 raster corners to EPSG:4326 [[south, west], [north, east]] for Leaflet.
    left, bottom, right, top = rasterio.transform.array_bounds(
        dst_height, dst_width, dst_transform
    )
    to_wgs84 = Transformer.from_crs(dst_crs, "EPSG:4326", always_xy=True)
    west, south = to_wgs84.transform(left, bottom)
    east, north = to_wgs84.transform(right, top)

    return {
        "png_path": str(out_png_path),
        "filename": out_png_path.name,
        "leaflet_bounds": [[round(south, 6), round(west, 6)], [round(north, 6), round(east, 6)]],
        "width_px": int(dst_width),
        "height_px": int(dst_height),
    }
