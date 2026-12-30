import { useState } from "react";
import {
  AlertTriangle,
  Download,
  ExternalLink,
  Eye,
  FileBarChart2,
  FileCode2,
  FileText,
} from "lucide-react";
import { apiUrl } from "../services/api.js";
import { AnimatedModal, MotionButton, MotionCard } from "../components/ui/MotionPrimitives.jsx";

export default function ReportsView({
  confirmedAoi,
  prediction,
  onNavigate,
  onToast,
}) {
  const [previewOpen, setPreviewOpen] = useState(false);
  const [previewText, setPreviewText] = useState("");
  const [loadingPreview, setLoadingPreview] = useState(false);

  function downloadAoiGeoJson() {
    if (!confirmedAoi) return;
    const blob = new Blob([JSON.stringify(confirmedAoi.geojson, null, 2)], {
      type: "application/geo+json",
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${confirmedAoi.aoi_id}_boundary_4326.geojson`;
    a.click();
    URL.revokeObjectURL(url);
    onToast?.("success", `Exported ${confirmedAoi.aoi_id}_boundary_4326.geojson`);
  }

  async function handleOpenPreview() {
    if (!confirmedAoi) return;
    try {
      setLoadingPreview(true);
      const res = await fetch(apiUrl(`/api/aoi/${confirmedAoi.aoi_id}/report?format=markdown`));
      const text = await res.text();
      if (!res.ok) {
        let msg = `Report unavailable (${res.status})`;
        try {
          msg = JSON.parse(text)?.detail || msg;
        } catch {
          // ignore
        }
        throw new Error(msg);
      }
      setPreviewText(text);
      setPreviewOpen(true);
    } catch (err) {
      onToast?.("error", err.message);
    } finally {
      setLoadingPreview(false);
    }
  }

  async function handleFetchReport(fmt, openTab = false) {
    if (!confirmedAoi) return;
    try {
      setLoadingPreview(true);
      const res = await fetch(apiUrl(`/api/aoi/${confirmedAoi.aoi_id}/report?format=${fmt}`));
      const text = await res.text();
      if (!res.ok) {
        let msg = `Report unavailable (${res.status})`;
        try {
          msg = JSON.parse(text)?.detail || msg;
        } catch {
          // ignore
        }
        throw new Error(msg);
      }
      const mime = fmt === "html" ? "text/html;charset=utf-8" : "text/markdown;charset=utf-8";
      const blob = new Blob([text], { type: mime });
      const url = URL.createObjectURL(blob);
      if (openTab) {
        window.open(url, "_blank", "noopener,noreferrer");
        setTimeout(() => URL.revokeObjectURL(url), 60000);
      } else {
        const a = document.createElement("a");
        a.href = url;
        a.download = `landora-ai-${confirmedAoi.aoi_id}_report.md`;
        a.click();
        URL.revokeObjectURL(url);
        onToast?.("success", `Downloaded landora-ai-${confirmedAoi.aoi_id}_report.md`);
      }
    } catch (err) {
      onToast?.("error", err.message);
    } finally {
      setLoadingPreview(false);
    }
  }

  if (!confirmedAoi) {
    return (
      <MotionCard hover={false}>
        <div className="empty-aoi-banner">
          <AlertTriangle size={18} className="accent-amber" />
          <div>
            <h3>No Study Polygon Confirmed</h3>
            <p className="muted-sm">
              Select a location on the <strong>3D Earth Globe</strong> and confirm a custom polygon in{" "}
              <strong>Satellite Map &amp; AOI</strong> before generating printable HTML, Markdown, or GeoJSON reports.
            </p>
            <MotionButton variant="primary" size="sm" onClick={() => onNavigate("map")}>
              Open Interactive GIS Map →
            </MotionButton>
          </div>
        </div>
      </MotionCard>
    );
  }

  return (
    <div className="view-stack">
      <MotionCard hover={false}>
        <div className="card-head-row wrap-gap">
          <div>
            <div className="title-with-icon">
              <FileBarChart2 size={18} className="accent-cyan" />
              <h3>Reports &amp; Geospatial Exports</h3>
            </div>
            <p className="muted-sm">
              Export verified baseline summaries, prediction methodologies, and polygon boundaries for{" "}
              <strong>{confirmedAoi.name}</strong> ({confirmedAoi.area_km2} km²).
            </p>
          </div>
          <span className="pill-tag pill-cyan">EPSG:{confirmedAoi.utm_epsg}</span>
        </div>

        <div className="reports-grid" style={{ marginTop: 16 }}>
          <div className="report-action-card">
            <div className="report-card-icon cyan">
              <Eye size={20} />
            </div>
            <h4>Interactive Report Preview</h4>
            <p className="muted-sm">
              Preview the complete Markdown analysis generated from your confirmed AOI&apos;s latest SQLite run.
            </p>
            <MotionButton
              variant="primary"
              size="md"
              disabled={loadingPreview}
              onClick={handleOpenPreview}
            >
              <Eye size={15} />
              {loadingPreview ? "Loading Preview..." : "Preview Report Modal"}
            </MotionButton>
          </div>

          <div className="report-action-card">
            <div className="report-card-icon teal">
              <FileText size={20} />
            </div>
            <h4>Printable HTML Report</h4>
            <p className="muted-sm">
              Clean browser-printable technical report with baseline land use, suitability weights, and disclaimers.
            </p>
            <MotionButton
              variant="accent"
              size="md"
              disabled={loadingPreview}
              onClick={() => handleFetchReport("html", true)}
            >
              <ExternalLink size={15} />
              Open HTML Report
            </MotionButton>
          </div>

          <div className="report-action-card">
            <div className="report-card-icon blue">
              <Download size={20} />
            </div>
            <h4>Markdown Export (.md)</h4>
            <p className="muted-sm">
              Structured Markdown tables and metrics ready for documentation, PDF conversion, or pitch decks.
            </p>
            <MotionButton
              variant="secondary"
              size="md"
              disabled={loadingPreview}
              onClick={() => handleFetchReport("markdown", false)}
            >
              <Download size={15} />
              Download .md
            </MotionButton>
          </div>

          <div className="report-action-card">
            <div className="report-card-icon cyan">
              <FileCode2 size={20} />
            </div>
            <h4>AOI Boundary GeoJSON</h4>
            <p className="muted-sm">
              Download the exact WGS84 (EPSG:4326) boundary GeoJSON clipped cleanly to your selected polygon.
            </p>
            <MotionButton variant="secondary" size="md" onClick={downloadAoiGeoJson}>
              <Download size={15} />
              Download .geojson
            </MotionButton>
          </div>
        </div>
      </MotionCard>

      {prediction && (
        <MotionCard hover={false}>
          <h3>Latest Session Prediction Snapshot</h3>
          <div className="kpi-grid-4" style={{ marginTop: 12 }}>
            <div className="kpi-tile">
              <span>Year Analyzed</span>
              <strong>{prediction.year}</strong>
              <small>{prediction.year_classification}</small>
            </div>
            <div className="kpi-tile">
              <span>Built-up Area</span>
              <strong>{prediction.urban_expansion.future_built_up_km2} km²</strong>
              <small>{prediction.urban_expansion.future_urban_share_pct}% of AOI</small>
            </div>
            <div className="kpi-tile">
              <span>Developable Land</span>
              <strong>{prediction.suitability.developable_area_km2} km²</strong>
              <small>Mean suitability {prediction.suitability.mean_suitability}</small>
            </div>
            <div className="kpi-tile">
              <span>Protected Water</span>
              <strong>{prediction.environmental_impact.water_area_km2} km²</strong>
              <small>Water+buffer excluded: {prediction.environmental_impact.water_and_buffer_km2} km²</small>
            </div>
          </div>
        </MotionCard>
      )}

      <AnimatedModal
        open={previewOpen}
        onClose={() => setPreviewOpen(false)}
        title={`Analysis Report — ${confirmedAoi.name}`}
        subtitle={`AOI ID: ${confirmedAoi.aoi_id} • Generated from real FastAPI GIS outputs`}
        maxWidth={860}
      >
        <pre className="report-preview-pre">{previewText}</pre>
      </AnimatedModal>
    </div>
  );
}
