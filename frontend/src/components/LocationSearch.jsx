import { useEffect, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  ArrowRight,
  CheckCircle2,
  ChevronDown,
  Compass,
  Edit3,
  Globe2,
  Layers,
  MapPin,
  PenTool,
  RotateCcw,
  Search,
  Trash2,
} from "lucide-react";
import { searchLocations } from "../services/api.js";
import { extractRingCoords } from "../utils/geoUtils.js";
import { MotionButton, PAGE_EASE } from "./ui/MotionPrimitives.jsx";

export default function LocationSearch({
  searchedLocation,
  onMoveToSearchedLocation,
  onReturnToGlobe,
  draftPolygon,
  confirmedAoi,
  isDrawing,
  isEditing,
  onStartDrawPolygon,
  onToggleEditPolygon,
  onDeleteDraftPolygon,
  onConfirmPolygon,
  onProceedToAnalysis,
  busy,
}) {
  const [query, setQuery] = useState("");
  const [results, setResults] = useState([]);
  const [searching, setSearching] = useState(false);
  const [searchError, setSearchError] = useState("");
  const [showCoords, setShowCoords] = useState(false);

  // Worldwide Nominatim typeahead suggestions
  useEffect(() => {
    const q = query.trim();
    if (q.length < 3) {
      if (q.length < 2) setResults([]);
      return undefined;
    }
    if (searchedLocation && q === searchedLocation.name) {
      return undefined;
    }
    const timer = setTimeout(async () => {
      try {
        setSearching(true);
        const data = await searchLocations(q, 5);
        setResults(data);
        setSearchError(data.length === 0 ? "No matching global places found." : "");
      } catch {
        // Explicit errors surfaced on submit
      } finally {
        setSearching(false);
      }
    }, 450);
    return () => clearTimeout(timer);
  }, [query, searchedLocation]);

  async function handleSearch(e) {
    e.preventDefault();
    const q = query.trim();
    if (q.length < 2) {
      setSearchError("Enter at least 2 characters (e.g. Tokyo, Berlin, Nairobi, Cairo).");
      return;
    }
    try {
      setSearching(true);
      setSearchError("");
      const data = await searchLocations(q, 6);
      setResults(data);
      if (data.length === 0) {
        setSearchError("No matching locations found. Try adding country or region.");
      }
    } catch (err) {
      setSearchError(err.message || "Location search failed.");
    } finally {
      setSearching(false);
    }
  }

  function handlePickResult(item) {
    setResults([]);
    setSearchError("");
    setQuery(item.name);
    onMoveToSearchedLocation({
      name: item.display_name.split(",").slice(0, 3).join(", "),
      display_name: item.display_name,
      lat: item.lat,
      lon: item.lon,
    });
  }

  const activeGeojson = draftPolygon?.geojson || confirmedAoi?.geojson;
  const activeAreaKm2 = draftPolygon?.areaKm2 ?? confirmedAoi?.area_km2 ?? null;
  const ringCoords = extractRingCoords(activeGeojson);

  return (
    <div className="workspace-controls-stack">
      <section className="saas-card">
        <div className="card-head-row">
          <div className="title-with-icon">
            <Search size={16} className="accent-cyan" />
            <h3>1. Search Global Location</h3>
          </div>
          {onReturnToGlobe && (
            <MotionButton variant="ghost" size="sm" onClick={onReturnToGlobe} disabled={busy}>
              <Globe2 size={13} />
              3D Globe
            </MotionButton>
          )}
        </div>

        <form onSubmit={handleSearch} className="search-row">
          <div className="input-icon-wrap">
            <MapPin size={15} className="input-prefix-icon" />
            <input
              type="text"
              value={query}
              onChange={(e) => {
                setQuery(e.target.value);
                if (e.target.value.trim().length < 2) setResults([]);
              }}
              placeholder="Search any city, country or place..."
              className="text-input with-prefix"
              disabled={busy}
            />
          </div>
          <MotionButton type="submit" variant="primary" size="md" disabled={searching || busy}>
            {searching ? "..." : "Find"}
          </MotionButton>
        </form>

        {searchError && <p className="inline-error">{searchError}</p>}

        <AnimatePresence>
          {results.length > 0 && (
            <motion.ul
              initial={{ opacity: 0, y: -6 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -6 }}
              transition={{ duration: 0.18, ease: PAGE_EASE }}
              className="search-results"
            >
              {results.map((item, idx) => (
                <li key={`${item.lat}-${item.lon}-${idx}`}>
                  <button
                    type="button"
                    className="search-result-btn"
                    onClick={() => handlePickResult(item)}
                  >
                    <strong>{item.name}</strong>
                    <span>{item.display_name}</span>
                  </button>
                </li>
              ))}
            </motion.ul>
          )}
        </AnimatePresence>

        {searchedLocation && (
          <div className="search-banner" style={{ marginTop: 10 }}>
            <div className="search-banner-info">
              <Compass size={14} className="accent-teal shrink-0" />
              <span>
                Focused: <strong>{searchedLocation.name}</strong> ({searchedLocation.lat.toFixed(4)}°,{" "}
                {searchedLocation.lon.toFixed(4)}°)
              </span>
            </div>
          </div>
        )}
      </section>

      <section className="saas-card">
        <div className="card-head-row">
          <div className="title-with-icon">
            <PenTool size={16} className="accent-teal" />
            <h3>2. Custom Polygon Boundary</h3>
          </div>
          {activeAreaKm2 !== null && (
            <span className="pill-tag pill-cyan">{activeAreaKm2} km²</span>
          )}
        </div>

        <p className="muted-sm" style={{ marginBottom: 12 }}>
          Use the map toolbar or buttons below to draw your exact analysis boundary. Only your
          confirmed polygon is sent to backend GIS processing.
        </p>

        <div className="tool-row">
          <MotionButton
            variant={isDrawing ? "accent" : "primary"}
            size="md"
            onClick={onStartDrawPolygon}
            disabled={busy}
            className="flex-1"
          >
            <PenTool size={15} />
            {isDrawing ? "Drawing... (Click points)" : "Draw Polygon"}
          </MotionButton>

          {draftPolygon && (
            <>
              <MotionButton
                variant={isEditing ? "accent" : "secondary"}
                size="sm"
                onClick={onToggleEditPolygon}
                disabled={busy}
              >
                <Edit3 size={14} />
                {isEditing ? "Done Editing" : "Edit"}
              </MotionButton>
              <MotionButton
                variant="secondary"
                size="sm"
                onClick={onDeleteDraftPolygon}
                disabled={busy}
                title="Delete draft polygon"
              >
                <Trash2 size={14} />
                Delete
              </MotionButton>
              <MotionButton
                variant="ghost"
                size="sm"
                onClick={() => {
                  onDeleteDraftPolygon();
                  setTimeout(() => onStartDrawPolygon(), 60);
                }}
                disabled={busy}
                title="Clear and redraw"
              >
                <RotateCcw size={14} />
                Redraw
              </MotionButton>
            </>
          )}
        </div>

        <AnimatePresence>
          {activeAreaKm2 !== null && (
            <motion.div
              initial={{ opacity: 0, y: 8 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -6 }}
              transition={{ duration: 0.2 }}
              className="poly-summary"
            >
              <div className="poly-meta-row">
                <span>Selected Location</span>
                <strong>{confirmedAoi?.name || searchedLocation?.name || "Custom Polygon"}</strong>
              </div>
              <div className="poly-meta-row">
                <span>Calculated Area</span>
                <strong className="tabular-nums">{activeAreaKm2} km²</strong>
              </div>
              <div className="poly-meta-row">
                <span>Confirmation Status</span>
                <span
                  className={
                    confirmedAoi && !draftPolygon?.dirty ? "status-ok" : "status-pending"
                  }
                >
                  {confirmedAoi && !draftPolygon?.dirty
                    ? "Confirmed"
                    : "Draft — Click Confirm Area"}
                </span>
              </div>
              {confirmedAoi && !draftPolygon?.dirty && (
                <>
                  <div className="poly-meta-row">
                    <span>Metric Projection</span>
                    <span className="mono-sm">EPSG:{confirmedAoi.utm_epsg}</span>
                  </div>
                  <div className="poly-meta-row">
                    <span>Centroid</span>
                    <span className="mono-sm">
                      {confirmedAoi.center_lat.toFixed(4)}, {confirmedAoi.center_lon.toFixed(4)}
                    </span>
                  </div>
                </>
              )}

              {ringCoords.length > 0 && (
                <div className="coords-wrap">
                  <button
                    type="button"
                    className="coords-toggle"
                    onClick={() => setShowCoords((v) => !v)}
                  >
                    <span>
                      Polygon Coordinates ({Math.max(0, ringCoords.length - 1)} vertices)
                    </span>
                    <ChevronDown
                      size={14}
                      style={{
                        transform: showCoords ? "rotate(180deg)" : "rotate(0deg)",
                        transition: "transform 0.18s ease",
                      }}
                    />
                  </button>
                  <AnimatePresence>
                    {showCoords && (
                      <motion.pre
                        initial={{ opacity: 0, height: 0 }}
                        animate={{ opacity: 1, height: "auto" }}
                        exit={{ opacity: 0, height: 0 }}
                        className="coords-box"
                      >
                        {ringCoords
                          .slice(0, -1)
                          .map((c, i) => `V${i + 1}: ${c[1].toFixed(5)}, ${c[0].toFixed(5)}`)
                          .join("\n")}
                      </motion.pre>
                    )}
                  </AnimatePresence>
                </div>
              )}
            </motion.div>
          )}
        </AnimatePresence>

        {draftPolygon ? (
          <MotionButton
            variant="confirm"
            size="md"
            className="btn-full"
            disabled={!draftPolygon || busy}
            onClick={onConfirmPolygon}
          >
            <CheckCircle2 size={16} />
            {busy ? "Confirming Area & Assessing Data..." : `Confirm Area (${draftPolygon.areaKm2} km²)`}
          </MotionButton>
        ) : (
          confirmedAoi &&
          onProceedToAnalysis && (
            <MotionButton
              variant="accent"
              size="md"
              className="btn-full"
              onClick={onProceedToAnalysis}
            >
              <Layers size={15} />
              Open Analysis &amp; Simulation
              <ArrowRight size={15} />
            </MotionButton>
          )
        )}
      </section>
    </div>
  );
}
