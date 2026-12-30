import { useState } from "react";
import { CheckCircle2, Database, Globe2, Mountain, RefreshCw, Route, Satellite } from "lucide-react";
import { assessAoiBaseline } from "../services/api.js";
import { MotionButton, MotionCard } from "../components/ui/MotionPrimitives.jsx";

const CATALOG = [
  {
    key: "s2_2026_composite",
    name: "Sentinel-2 L2A (2026 Cloud-Masked Composite)",
    resolution: "10 m",
    coverage: "Global Live 2026 Observations (AWS Earth Search)",
    format: "Cloud-Optimized GeoTIFF + SCL Cloud Mask",
    usage: "Preferred 2026 baseline composite with per-scene cloud %, valid coverage %, and pixel confidence.",
    icon: Satellite,
  },
  {
    key: "io_lulc",
    name: "Impact Observatory / Esri Annual LULC V2",
    resolution: "10 m",
    coverage: "Global Annual (2017–2023)",
    format: "Cloud-Optimized GeoTIFF (Planetary Computer STAC)",
    usage: "10 m multi-year historical series & automatic latest reliable pre-classified fallback (2023).",
    icon: Globe2,
  },
  {
    key: "glc_fcs30d",
    name: "OpenLandMap GLC_FCS30D",
    resolution: "30 m",
    coverage: "Global Annual (2016–2022)",
    format: "Cloud-Optimized GeoTIFF (GDAL /vsicurl/)",
    usage: "Extended historical time-series (2016–2022) capturing long-term expansion.",
    icon: Database,
  },
  {
    key: "worldcover",
    name: "ESA WorldCover (2020 & 2021) & CDSE LCM10",
    resolution: "10 m",
    coverage: "Historical Benchmark (2020–2021; CDSE LCM10 2020 req. auth)",
    format: "Cloud-Optimized GeoTIFF (AWS / CDSE STAC)",
    usage: "Historical reference layers; 2026 CLMS LCM10 not yet released on CDSE STAC.",
    icon: Globe2,
  },
  {
    key: "osm",
    name: "OpenStreetMap Overpass API",
    resolution: "Vector",
    coverage: "Global Live Features",
    format: "GeoJSON (Clipped to Polygon Boundary)",
    usage: "Road networks, building footprints & protected water polygons/waterways.",
    icon: Route,
  },
  {
    key: "dem",
    name: "Copernicus DEM GLO-30",
    resolution: "30 m",
    coverage: "Global Elevation Model",
    format: "Cloud-Optimized GeoTIFF (AWS S3)",
    usage: "Elevation & terrain slope derivation; excludes steep slopes from urban allocation.",
    icon: Mountain,
  },
];

export default function DataSourcesView({
  confirmedAoi,
  overview,
  onRefreshOverview,
  onNavigate,
  onToast,
}) {
  const [fetching, setFetching] = useState(false);

  const aoiDatasets = confirmedAoi
    ? (overview?.datasets || []).filter((d) => d.aoi_id === confirmedAoi.aoi_id)
    : [];

  async function handleSyncData() {
    if (!confirmedAoi) {
      onToast?.("error", "Confirm a custom polygon first.");
      return;
    }
    try {
      setFetching(true);
      await assessAoiBaseline(confirmedAoi.aoi_id, {
        include_dem: true,
        include_buildings: true,
        force_refresh: true,
      });
      await onRefreshOverview?.();
      onToast?.("success", `Verified & synced datasets for ${confirmedAoi.name}.`);
    } catch (err) {
      onToast?.("error", `Dataset sync failed: ${err.message}`);
    } finally {
      setFetching(false);
    }
  }

  return (
    <div className="view-stack">
      <MotionCard hover={false}>
        <div className="card-head-row wrap-gap">
          <div>
            <div className="title-with-icon">
              <Database size={18} className="accent-cyan" />
              <h3>Global Public Satellite &amp; Vector Data Sources</h3>
            </div>
            <p className="muted-sm">
              Worldwide location-independent ingestion retrieving only the raster windows &amp; vectors inside your confirmed polygon.
            </p>
          </div>
          {confirmedAoi ? (
            <MotionButton
              variant="primary"
              size="md"
              disabled={fetching}
              onClick={handleSyncData}
            >
              <RefreshCw size={15} className={fetching ? "spin-icon" : ""} />
              {fetching ? "Assessing Datasets..." : `Re-Assess Baseline (${confirmedAoi.name})`}
            </MotionButton>
          ) : (
            <MotionButton variant="secondary" size="md" onClick={() => onNavigate("globe")}>
              Select Study Location First →
            </MotionButton>
          )}
        </div>

        <div className="catalog-grid" style={{ marginTop: 16 }}>
          {CATALOG.map((item) => {
            const Icon = item.icon;
            return (
              <div key={item.key} className="catalog-card">
                <div className="catalog-head">
                  <div className="kpi-icon-badge cyan">
                    <Icon size={18} />
                  </div>
                  <div>
                    <h4>{item.name}</h4>
                    <span className="pill-tag pill-teal">{item.resolution}</span>
                  </div>
                </div>
                <p className="muted-sm" style={{ marginTop: 8 }}>
                  {item.usage}
                </p>
                <div className="catalog-meta">
                  <span>{item.coverage}</span>
                  <span>{item.format}</span>
                </div>
              </div>
            );
          })}
        </div>
      </MotionCard>

      <MotionCard hover={false}>
        <div className="card-head-row wrap-gap">
          <h3>
            {confirmedAoi
              ? `Local Cache Status — ${confirmedAoi.name} (${confirmedAoi.aoi_id})`
              : "All Cached AOI Datasets (SQLite)"}
          </h3>
          <span className="pill-tag pill-cyan">
            {(confirmedAoi ? aoiDatasets : overview?.datasets || []).length} records
          </span>
        </div>

        {(confirmedAoi ? aoiDatasets : overview?.datasets || []).length === 0 ? (
          <div className="empty-box" style={{ marginTop: 12 }}>
            <p>
              No cached files logged for this polygon yet. Confirm a polygon or run baseline assessment.
            </p>
          </div>
        ) : (
          <div className="table-wrap" style={{ marginTop: 12 }}>
            <table className="compare-table">
              <thead>
                <tr>
                  <th>AOI ID</th>
                  <th>Dataset Layer</th>
                  <th>CRS / Coverage</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {(confirmedAoi ? aoiDatasets : overview?.datasets || []).map((ds, i) => (
                  <tr key={`${ds.aoi_id}-${ds.dataset_type}-${i}`}>
                    <td className="mono-sm">{ds.aoi_id}</td>
                    <td>
                      <strong>{ds.dataset_type}</strong>
                    </td>
                    <td className="muted-sm">
                      {ds.metadata?.crs || "EPSG:4326"}
                      {ds.metadata?.baseline_year ? ` • Year ${ds.metadata.baseline_year}` : ""}
                      {ds.metadata?.valid_coverage_pct !== undefined
                        ? ` • ${ds.metadata.valid_coverage_pct}% valid`
                        : ds.metadata?.feature_count !== undefined
                        ? ` • ${ds.metadata.feature_count} features`
                        : ""}
                    </td>
                    <td>
                      <span className={ds.status === "ready" ? "status-ok" : "status-pending"}>
                        <CheckCircle2 size={13} /> {ds.status}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </MotionCard>
    </div>
  );
}
