# GIS & Simulation Methodology — Landora Ai

## 1. Global Satellite & Vector Ingestion
- **Preferred 2026 Baseline (Sentinel-2 L2A 10 m):** Streams seasonal cloud-masked Cloud-Optimized GeoTIFF windows from AWS Earth Search STAC, using SCL cloud/shadow masking, NDVI/NDBI/NDWI/BSI spectral features, and multi-source agreement scoring. Observation dates, scene cloud %, valid coverage %, and pixel confidence are tracked explicitly.
- **Verified Pre-Classified Fallback Archives:** When reliable 2026 cloud-free Sentinel-2 scenes are unavailable for a polygon, the platform queries **Impact Observatory / Esri 10 m Annual LULC (2023)** and **ESA WorldCover (2021)** and requires explicit user confirmation before simulation—never labeling historical archives as 2026 data.
- **Historical Observations (2016–2026):** Combines OpenLandMap **GLC_FCS30D (30 m)**, **ESA WorldCover (10 m)**, **IO LULC (10 m)**, and **Sentinel-2 L2A (2026)** inside the polygon, reporting missing years transparently without fabricating trends.
- **OpenStreetMap & Elevation:** Overpass API extracts polygon-clipped roads, water features, protected areas, and buildings; **Copernicus DEM GLO-30 (30 m)** provides slope exclusions.

## 2. Hard Exclusions
Allocation suitability is strictly masked to `0` across:
- `NoData / Unclassified (0)`
- Existing Built-up (`50`) & OSM Building Footprints
- Water Bodies (`80`), Wetlands (`90`), Mangroves (`95`), Snow/Ice (`70`), OSM water polygons/waterways + configurable buffer (default `50 m`)
- Protected nature reserves / conservation polygons (`boundary=protected_area`, `national_park`, `nature_reserve`)
- Steep slopes exceeding configurable threshold (default `25°`)

## 3. Weighted Suitability Scoring
Over developable pixels (`M = 1`):
$$S = w_{\text{road}} F_{\text{road}} + w_{\text{urban}} F_{\text{urban}} + w_{\text{lc}} F_{\text{lc}} + w_{\text{slope}} F_{\text{slope}}$$
Where $F_{\text{road}} = \exp(-d_{\text{road}} / 400\,\text{m})$, $F_{\text{urban}} = \exp(-d_{\text{urban}} / 600\,\text{m})$, $F_{\text{slope}} = \max(0, 1 - \text{slope} / \text{max\_slope})$, and $F_{\text{lc}}$ weights existing land cover.

## 4. Iterative Allocation & Validation
Target built-up expansion is allocated across iterative waves weighting static suitability $S$ alongside a `5 × 5` focal neighborhood built-up density $N_{\text{urban}}$. Generated rasters undergo automated integrity checks (`valid_classified_area_km2 == sum(7×7 transition_matrix_km2)`, water preservation, polygon clipping, zero symbol distortion). All future scenarios (`2031–2076`) are **exploratory rule-based GIS simulations**, not guaranteed forecasts.
