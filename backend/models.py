"""Pydantic models for API requests and responses."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    """Health check payload verifying API, SQLite, worker queue, and GIS library status."""

    status: str
    app_name: str
    app_version: str = "1.0.0"
    app_env: str = "development"
    database_connected: bool
    gis_libraries: dict[str, str]
    data_directories_ready: bool
    queue_backend: str = "sqlite_worker"
    queue_stats: dict[str, Any] = Field(default_factory=dict)


class ReadinessResponse(BaseModel):
    """Strict production readiness payload verifying storage, GIS deps, DB, and active workers."""

    ready: bool
    status: str
    app_name: str
    app_env: str
    checks: dict[str, Any]
    warnings: list[str] = Field(default_factory=list)


class LocationResult(BaseModel):
    """Geocoded location search result from OpenStreetMap Nominatim."""

    display_name: str
    name: str
    lat: float
    lon: float
    place_type: str | None = None
    boundingbox: list[float] | None = None


class CreateSquareAOIRequest(BaseModel):
    """Request to generate an accurate metric square/rectangle study area around a center."""

    name: str = Field(..., min_length=1, max_length=120)
    center_lat: float = Field(..., ge=-80.0, le=84.0)
    center_lon: float = Field(..., ge=-180.0, le=180.0)
    width_km: float = Field(default=10.0, ge=1.0, le=25.0)
    height_km: float = Field(default=10.0, ge=1.0, le=25.0)


class CreateBBoxAOIRequest(BaseModel):
    """Request to register a custom bounding box drawn by the user on the map."""

    name: str = Field(default="Custom Study Area", min_length=1, max_length=120)
    min_lon: float = Field(..., ge=-180.0, le=180.0)
    min_lat: float = Field(..., ge=-80.0, le=84.0)
    max_lon: float = Field(..., ge=-180.0, le=180.0)
    max_lat: float = Field(..., ge=-80.0, le=84.0)


class CreatePolygonAOIRequest(BaseModel):
    """Request to validate and register a user-drawn custom polygon AOI."""

    name: str = Field(default="Custom Study Polygon", min_length=1, max_length=120)
    polygon_geojson: dict[str, Any]


class AOIResponse(BaseModel):
    """Study area (AOI) metadata and EPSG:4326 GeoJSON boundary."""

    aoi_id: str
    name: str
    center_lat: float
    center_lon: float
    width_km: float
    height_km: float
    area_km2: float
    utm_epsg: int
    utm_zone_label: str
    bbox_wgs84: list[float]
    utm_bounds: list[float]
    geojson: dict[str, Any]
    created_at: str


class FetchDataRequest(BaseModel):
    """Options for fetching real geospatial datasets for a study area."""

    include_dem: bool = True
    include_buildings: bool = True
    force_refresh: bool = False


class DatasetRecord(BaseModel):
    """Status and metadata for a single downloaded/cached geospatial dataset."""

    dataset_type: str
    status: str
    cache_hit: bool
    file_path: str
    source_url: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class FetchDataResponse(BaseModel):
    """Combined dataset ingestion summary for an AOI."""

    aoi_id: str
    datasets: dict[str, DatasetRecord]
    warnings: list[str] = Field(default_factory=list)


class LandUseAnalysisResponse(BaseModel):
    """Baseline 10m UTM land-use breakdown, quality metadata, terrain summary, and map overlay."""

    aoi_id: str
    baseline_year: int = 2026
    baseline_source: str = ""
    baseline_quality: dict[str, Any] = Field(default_factory=dict)
    grid_shape: list[int]
    resolution_m: float
    total_area_km2: float
    classified_area_km2: float
    classes: list[dict[str, Any]]
    groups: list[dict[str, Any]]
    osm_counts: dict[str, int]
    terrain: dict[str, Any] | None = None
    overlay: dict[str, Any]
    legend: list[dict[str, Any]]


class SuitabilityWeights(BaseModel):
    """Configurable weights for multi-criteria GIS suitability scoring."""

    road_proximity: float = Field(default=0.35, ge=0.0, le=1.0)
    urban_proximity: float = Field(default=0.30, ge=0.0, le=1.0)
    landcover_suitability: float = Field(default=0.20, ge=0.0, le=1.0)
    terrain_slope: float = Field(default=0.15, ge=0.0, le=1.0)
    water_buffer_m: float = Field(default=50.0, ge=0.0, le=500.0)
    max_slope_deg: float = Field(default=25.0, ge=5.0, le=60.0)


class SuitabilityResponse(BaseModel):
    """Weighted development suitability metrics, exclusions, histogram, and overlay."""

    aoi_id: str
    normalized_weights: dict[str, float]
    total_area_km2: float
    developable_area_km2: float
    excluded_breakdown_km2: dict[str, float]
    suitability_bands_km2: dict[str, float]
    mean_suitability: float
    histogram: dict[str, list[Any]]
    dem_used: bool
    overlay: dict[str, Any]


class SimulationRequest(BaseModel):
    """Configuration for Low, Medium, and High urban growth scenarios."""

    weights: SuitabilityWeights = Field(default_factory=SuitabilityWeights)
    low_growth_pct: float = Field(default=10.0, ge=1.0, le=100.0)
    medium_growth_pct: float = Field(default=25.0, ge=2.0, le=150.0)
    high_growth_pct: float = Field(default=50.0, ge=5.0, le=250.0)
    neighborhood_weight: float = Field(default=0.22, ge=0.0, le=0.6)


class SimulationResponse(BaseModel):
    """Multi-scenario simulation results, land-conversion impacts, and overlays."""

    run_id: str
    aoi_id: str
    suitability: SuitabilityResponse
    scenarios: dict[str, Any]
    comparison: list[dict[str, Any]]
    disclaimer: str


class FutureGrowthAssumptions(BaseModel):
    """User-configurable assumed annual urban growth rates (% per year over 2021)."""

    low_annual_rate_pct: float = Field(default=1.0, ge=0.1, le=10.0)
    medium_annual_rate_pct: float = Field(default=2.2, ge=0.2, le=15.0)
    high_annual_rate_pct: float = Field(default=4.0, ge=0.5, le=20.0)
    neighborhood_weight: float = Field(default=0.22, ge=0.0, le=0.6)


class FutureSimulationRequest(BaseModel):
    """Configuration for cumulative year-wise (2030/2040/2050) urban growth simulation."""

    years: list[int] = Field(default_factory=lambda: [2030, 2040, 2050])
    scenarios: list[str] = Field(default_factory=lambda: ["low", "medium", "high"])
    weights: SuitabilityWeights = Field(default_factory=SuitabilityWeights)
    assumptions: FutureGrowthAssumptions = Field(default_factory=FutureGrowthAssumptions)


class FutureSimulationResponse(BaseModel):
    """Cumulative year-wise future urban growth maps, statistics, and transparency metadata."""

    sim_id: str
    aoi_id: str
    baseline_year: int
    selected_years: list[int]
    selected_scenarios: list[str]
    assumptions: dict[str, Any]
    suitability: SuitabilityResponse
    baseline_stats: dict[str, Any]
    scenarios: dict[str, Any]
    year_comparison: list[dict[str, Any]]
    scenario_comparison: list[dict[str, Any]]
    methodology_notes: list[str]
    disclaimer: str


class SimplePredictionRequest(BaseModel):
    """Single-year urban growth prediction request anchored to a confirmed polygon."""

    name: str = Field(default="Selected Study Area", min_length=1, max_length=120)
    polygon_geojson: dict[str, Any] | None = None
    aoi_id: str | None = None
    year: int = Field(default=2031)
    growth_profile: str = Field(default="moderate")
    annual_growth_rate_pct: float | None = Field(default=None, ge=0.1, le=15.0)
    neighborhood_weight: float = Field(default=0.22, ge=0.0, le=0.6)
    weights: SuitabilityWeights = Field(default_factory=SuitabilityWeights)
    include_dem: bool = True
    include_buildings: bool = True


class SimplePredictionResponse(BaseModel):
    """Unified single-year prediction output for accordion sections and Leaflet map."""

    prediction_id: str
    aoi: AOIResponse
    year: int
    baseline_year: int
    baseline_source: str = ""
    baseline_quality: dict[str, Any] = Field(default_factory=dict)
    horizon_years: int
    year_classification: str
    year_label: str
    is_simulated: bool
    overlay: dict[str, Any]
    baseline_overlay: dict[str, Any]
    suitability_overlay: dict[str, Any]
    datasets: dict[str, Any]
    warnings: list[str] = Field(default_factory=list)
    landuse_summary: dict[str, Any]
    urban_expansion: dict[str, Any]
    landuse_changes: dict[str, Any]
    environmental_impact: dict[str, Any]
    suitability: SuitabilityResponse
    prediction_details: dict[str, Any]
    validation_checks: dict[str, Any] = Field(default_factory=dict)


class PredictionJobRequest(SimplePredictionRequest):
    """Asynchronous prediction job request with cache-bypass flag."""

    force_refresh: bool = False


class PredictionJobStatusResponse(BaseModel):
    """Live background prediction job status, real stage metrics, and timings."""

    job_id: str
    client_id: str
    aoi_id: str | None = None
    cache_key: str
    target_year: int | None = None
    aoi_name: str | None = None
    growth_profile: str = "moderate"
    status: str
    stage: str
    progress_pct: int
    message: str
    timings: dict[str, Any] = Field(default_factory=dict)
    elapsed_s: float = 0.0
    result_sim_id: str | None = None
    result_aoi_id: str | None = None
    cache_hit: bool = False
    error: str | None = None
    attempts: int = 0
    max_attempts: int = 2
    cancel_requested: bool = False
    worker_id: str | None = None
    is_active: bool
    is_terminal: bool
    created_at: str
    updated_at: str
    started_at: str | None = None
    completed_at: str | None = None
