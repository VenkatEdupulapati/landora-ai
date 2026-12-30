import { useEffect, useRef, useState } from "react";
import { AnimatePresence, motion, useReducedMotion } from "framer-motion";
import {
  Cartesian2,
  Cartesian3,
  Cartographic,
  Color,
  Ellipsoid,
  Math as CesiumMath,
  ScreenSpaceEventHandler,
  ScreenSpaceEventType,
  UrlTemplateImageryProvider,
  Viewer,
} from "cesium";
import {
  Compass,
  Globe2,
  Loader2,
  MapPin,
  Navigation,
  Pause,
  Play,
  Search,
  Sparkles,
  X,
} from "lucide-react";
import { reverseGeocodeLocation, searchLocations } from "../services/api.js";
import { MotionButton, PAGE_EASE } from "./ui/MotionPrimitives.jsx";

export default function GlobeLanding({
  selectedLocation,
  onSelectLocation,
  onConfirmSelectArea,
  onOpenNavDrawer,
  health,
}) {
  const globeHostRef = useRef(null);
  const viewerRef = useRef(null);
  const markerEntityRef = useRef(null);
  const autoRotateRef = useRef(true);
  const shouldReduceMotion = useReducedMotion();

  const [autoRotate, setAutoRotate] = useState(!shouldReduceMotion);
  const [globeError, setGlobeError] = useState("");
  const [imageryMode, setImageryMode] = useState("satellite");

  const [query, setQuery] = useState("");
  const [suggestions, setSuggestions] = useState([]);
  const [searching, setSearching] = useState(false);
  const [searchErr, setSearchErr] = useState("");
  const [resolvingClick, setResolvingClick] = useState(false);
  const [diving, setDiving] = useState(false);

  useEffect(() => {
    autoRotateRef.current = autoRotate && !shouldReduceMotion && !selectedLocation;
  }, [autoRotate, shouldReduceMotion, selectedLocation]);

  // Helper to place/update glowing cyan marker on the 3D globe
  const updateGlobeMarker = (lat, lon, label) => {
    const viewer = viewerRef.current;
    if (!viewer) return;
    if (markerEntityRef.current) {
      viewer.entities.remove(markerEntityRef.current);
      markerEntityRef.current = null;
    }
    markerEntityRef.current = viewer.entities.add({
      position: Cartesian3.fromDegrees(lon, lat, 0),
      point: {
        pixelSize: 13,
        color: Color.fromCssColorString("#22d3ee"),
        outlineColor: Color.fromCssColorString("#082f49"),
        outlineWidth: 3,
      },
      ellipse: {
        semiMinorAxis: 48000.0,
        semiMajorAxis: 48000.0,
        material: Color.fromCssColorString("#06b6d4").withAlpha(0.24),
        outline: true,
        outlineColor: Color.fromCssColorString("#22d3ee").withAlpha(0.85),
        outlineWidth: 2,
      },
      label: {
        text: label || `${lat.toFixed(3)}°, ${lon.toFixed(3)}°`,
        font: "600 13px Inter, Segoe UI, sans-serif",
        fillColor: Color.WHITE,
        outlineColor: Color.fromCssColorString("#020617"),
        outlineWidth: 3,
        style: 2,
        pixelOffset: new Cartesian2(0, -26),
        showBackground: true,
        backgroundColor: Color.fromCssColorString("#0b1120").withAlpha(0.82),
      },
    });
  };

  const flyToCoordinates = (lat, lon, heightMeters = 620000, duration = 1.45) => {
    const viewer = viewerRef.current;
    if (!viewer || viewer.isDestroyed()) return Promise.resolve();
    const dur = shouldReduceMotion ? 0.05 : duration;
    return new Promise((resolve) => {
      let settled = false;
      const done = () => {
        if (!settled) {
          settled = true;
          clearTimeout(timer);
          resolve();
        }
      };
      const timer = setTimeout(done, Math.round(dur * 1000) + 350);
      try {
        viewer.camera.flyTo({
          destination: Cartesian3.fromDegrees(lon, lat, heightMeters),
          duration: dur,
          complete: done,
          cancel: done,
        });
      } catch {
        done();
      }
    });
  };

  // Initialize interactive Cesium 3D globe without requiring any Ion access token
  useEffect(() => {
    if (!globeHostRef.current || viewerRef.current) return undefined;

    const hiddenCredit = document.createElement("div");
    hiddenCredit.style.display = "none";

    let viewer;
    let handler;
    let tickRemover;

    try {
      viewer = new Viewer(globeHostRef.current, {
        baseLayer: false,
        animation: false,
        timeline: false,
        geocoder: false,
        homeButton: false,
        sceneModePicker: false,
        navigationHelpButton: false,
        baseLayerPicker: false,
        fullscreenButton: false,
        infoBox: false,
        selectionIndicator: false,
        creditContainer: hiddenCredit,
        msaaSamples: 4,
      });

      const scene = viewer.scene;
      scene.backgroundColor = Color.fromCssColorString("#030712");
      scene.globe.baseColor = Color.fromCssColorString("#0b1d36");
      scene.globe.enableLighting = false;
      scene.globe.showGroundAtmosphere = true;
      if (scene.skyAtmosphere) {
        scene.skyAtmosphere.show = true;
        scene.skyAtmosphere.brightnessShift = 0.06;
        scene.skyAtmosphere.saturationShift = 0.12;
      }
      if (scene.skyBox) {
        scene.skyBox.show = true;
      }

      // Free token-less global Esri satellite imagery with automatic OSM fallback
      const satelliteProvider = new UrlTemplateImageryProvider({
        url: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
        maximumLevel: 18,
        credit: "Esri World Imagery",
      });

      let tileFailures = 0;
      satelliteProvider.errorEvent.addEventListener(() => {
        tileFailures += 1;
        if (tileFailures === 6 && viewer && !viewer.isDestroyed()) {
          viewer.imageryLayers.removeAll();
          viewer.imageryLayers.addImageryProvider(
            new UrlTemplateImageryProvider({
              url: "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
              maximumLevel: 18,
              credit: "OpenStreetMap contributors",
            })
          );
          setImageryMode("osm-fallback");
        }
      });
      viewer.imageryLayers.addImageryProvider(satelliteProvider);

      // Start camera centered globally at orbital altitude
      viewer.camera.setView({
        destination: Cartesian3.fromDegrees(22.0, 18.0, 19500000),
      });

      // Gentle continuous Earth spin while idle
      tickRemover = viewer.clock.onTick.addEventListener(() => {
        if (autoRotateRef.current && viewer && !viewer.isDestroyed()) {
          viewer.camera.rotate(Cartesian3.UNIT_Z, -0.00055);
        }
      });

      // Pause auto-rotation as soon as user starts dragging or zooming
      handler = new ScreenSpaceEventHandler(viewer.scene.canvas);
      handler.setInputAction(() => {
        autoRotateRef.current = false;
        setAutoRotate(false);
      }, ScreenSpaceEventType.LEFT_DOWN);

      handler.setInputAction(async (movement) => {
        const picked = viewer.camera.pickEllipsoid(movement.position, Ellipsoid.WGS84);
        if (!picked) return;
        const carto = Cartographic.fromCartesian(picked);
        const lat = Number(CesiumMath.toDegrees(carto.latitude).toFixed(5));
        const lon = Number(CesiumMath.toDegrees(carto.longitude).toFixed(5));

        autoRotateRef.current = false;
        setAutoRotate(false);
        setResolvingClick(true);
        setSearchErr("");
        updateGlobeMarker(lat, lon, `${lat.toFixed(3)}°, ${lon.toFixed(3)}°`);
        flyToCoordinates(lat, lon, 620000, 1.35);

        try {
          const info = await reverseGeocodeLocation(lat, lon);
          updateGlobeMarker(info.lat, info.lon, info.name);
          onSelectLocation(info);
        } catch {
          const fallbackLoc = {
            name: `Region (${lat.toFixed(3)}°, ${lon.toFixed(3)}°)`,
            display_name: `Coordinates ${lat.toFixed(5)}, ${lon.toFixed(5)}`,
            lat,
            lon,
          };
          onSelectLocation(fallbackLoc);
        } finally {
          setResolvingClick(false);
        }
      }, ScreenSpaceEventType.LEFT_CLICK);

      viewerRef.current = viewer;
    } catch (err) {
      setGlobeError(
        `Interactive 3D WebGL globe could not initialize (${err?.message || "WebGL unavailable"}). Use the global search bar below to select any location worldwide.`
      );
    }

    return () => {
      try {
        tickRemover?.();
        handler?.destroy();
        if (viewer && !viewer.isDestroyed()) {
          viewer.destroy();
        }
      } catch {
        // ignore cleanup errors
      }
      viewerRef.current = null;
      markerEntityRef.current = null;
    };
  }, []);

  // Re-sync marker if selectedLocation comes from search bar or external reset
  useEffect(() => {
    if (!selectedLocation) {
      const viewer = viewerRef.current;
      if (viewer && markerEntityRef.current) {
        viewer.entities.remove(markerEntityRef.current);
        markerEntityRef.current = null;
      }
      return;
    }
    updateGlobeMarker(selectedLocation.lat, selectedLocation.lon, selectedLocation.name);
  }, [selectedLocation]);

  // Debounced worldwide search typeahead suggestions
  useEffect(() => {
    const q = query.trim();
    if (q.length < 3) {
      if (q.length < 2) setSuggestions([]);
      return undefined;
    }
    const timer = setTimeout(async () => {
      try {
        setSearching(true);
        const list = await searchLocations(q, 5);
        setSuggestions(list);
        setSearchErr(list.length === 0 ? "No matching global places found." : "");
      } catch {
        // Handled explicitly on manual submit
      } finally {
        setSearching(false);
      }
    }, 420);
    return () => clearTimeout(timer);
  }, [query]);

  async function handleSearchSubmit(e) {
    e.preventDefault();
    const q = query.trim();
    if (q.length < 2) {
      setSearchErr("Enter at least 2 characters (e.g. Tokyo, Nairobi, London, Sao Paulo).");
      return;
    }
    try {
      setSearching(true);
      setSearchErr("");
      const list = await searchLocations(q, 6);
      setSuggestions(list);
      if (list.length === 0) {
        setSearchErr("No locations found. Try including city and country name.");
      }
    } catch (err) {
      setSearchErr(err.message || "Location search unavailable. Click any point on the globe directly.");
    } finally {
      setSearching(false);
    }
  }

  function handlePickSuggestion(item) {
    setSuggestions([]);
    setSearchErr("");
    setQuery(item.name);
    setAutoRotate(false);
    const loc = {
      name: item.display_name.split(",").slice(0, 3).join(", "),
      display_name: item.display_name,
      lat: item.lat,
      lon: item.lon,
    };
    onSelectLocation(loc);
    updateGlobeMarker(loc.lat, loc.lon, loc.name);
    flyToCoordinates(loc.lat, loc.lon, 380000, 1.5);
  }

  function handleExploreEarth() {
    onSelectLocation(null);
    setSuggestions([]);
    setSearchErr("");
    setAutoRotate(true);
    const viewer = viewerRef.current;
    if (viewer) {
      viewer.camera.flyTo({
        destination: Cartesian3.fromDegrees(20.0, 15.0, 18500000),
        duration: shouldReduceMotion ? 0.05 : 1.1,
      });
    }
  }

  async function handleDiveToArea() {
    if (!selectedLocation) return;
    setDiving(true);
    await flyToCoordinates(selectedLocation.lat, selectedLocation.lon, 55000, 0.72);
    setDiving(false);
    onConfirmSelectArea(selectedLocation);
  }

  return (
    <div className="globe-stage">
      {/* Live interactive Cesium 3D Earth canvas */}
      <div ref={globeHostRef} className="cesium-canvas-host" />

      {/* Subtle radial atmosphere vignette framing UI legibility */}
      <div className="globe-vignette" aria-hidden="true" />

      {globeError && (
        <div className="globe-fallback-card">
          <Globe2 size={32} className="accent-cyan" />
          <p>{globeError}</p>
        </div>
      )}

      {/* Top Glass Header + Search HUD Stack */}
      <div className="globe-top-chrome">
        <motion.header
          initial={{ opacity: 0, y: -14 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.45, ease: PAGE_EASE }}
          className="globe-hud-top"
        >
          <div className="globe-brand-block">
            <div className="globe-brand-mark">
              <Globe2 size={22} />
            </div>
            <div>
              <div className="globe-brand-eyebrow">LANDORA AI • URBAN VISION</div>
              <h1 className="globe-brand-title">Global Urban Growth &amp; Land Intelligence</h1>
              <p className="globe-brand-sub">
                Explore the world. Understand the past. Simulate the future.
              </p>
            </div>
          </div>

          <div className="globe-top-actions">
            <span className={`pill-tag ${health?.status === "ok" ? "pill-teal" : "pill-amber"}`}>
              {health?.status === "ok" ? "GIS Engine Ready" : "Connecting API"}
            </span>
            <MotionButton variant="secondary" size="sm" onClick={handleExploreEarth}>
              <Compass size={14} />
              Explore Earth
            </MotionButton>
            {onOpenNavDrawer && (
              <MotionButton variant="secondary" size="sm" onClick={onOpenNavDrawer}>
                Workspace Menu
              </MotionButton>
            )}
          </div>
        </motion.header>

        {/* Global Search Box */}
        <motion.div
          initial={{ opacity: 0, y: 12 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.45, delay: 0.1, ease: PAGE_EASE }}
          className="globe-search-dock"
        >
          <form onSubmit={handleSearchSubmit} className="globe-search-form">
            <Search size={17} className="globe-search-icon" />
            <input
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search any city, country or location worldwide..."
              className="globe-search-input"
              aria-label="Search worldwide locations"
            />
            {query && (
              <button
                type="button"
                className="icon-btn-clear"
                onClick={() => {
                  setQuery("");
                  setSuggestions([]);
                  setSearchErr("");
                }}
                aria-label="Clear search"
              >
                <X size={15} />
              </button>
            )}
            <MotionButton type="submit" variant="accent" size="md" disabled={searching}>
              {searching ? <Loader2 size={15} className="spin-icon" /> : "Search"}
            </MotionButton>
          </form>

          {searchErr && <div className="globe-search-error">{searchErr}</div>}

          <AnimatePresence>
            {suggestions.length > 0 && (
              <motion.ul
                initial={{ opacity: 0, y: -6 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -6 }}
                transition={{ duration: 0.18 }}
                className="globe-suggestions-list"
              >
                {suggestions.map((item, idx) => (
                  <li key={`${item.lat}-${item.lon}-${idx}`}>
                    <button
                      type="button"
                      className="globe-suggestion-btn"
                      onClick={() => handlePickSuggestion(item)}
                    >
                      <MapPin size={14} className="accent-cyan shrink-0" />
                      <div>
                        <strong>{item.name}</strong>
                        <span>{item.display_name}</span>
                      </div>
                    </button>
                  </li>
                ))}
              </motion.ul>
            )}
          </AnimatePresence>
        </motion.div>
      </div>

      {/* Selected Location Floating Action Panel */}
      <AnimatePresence>
        {(selectedLocation || resolvingClick) && (
          <motion.aside
            initial={{ opacity: 0, x: 24, scale: 0.96 }}
            animate={{ opacity: 1, x: 0, scale: 1 }}
            exit={{ opacity: 0, x: 24, scale: 0.96 }}
            transition={{ duration: 0.25, ease: PAGE_EASE }}
            className="globe-selection-card"
          >
            <div className="card-head-row">
              <div className="title-with-icon">
                <Sparkles size={15} className="accent-cyan" />
                <span className="pill-tag pill-cyan">Selected Globe Target</span>
              </div>
              <button
                type="button"
                className="icon-btn"
                onClick={() => onSelectLocation(null)}
                aria-label="Clear selected location"
              >
                <X size={15} />
              </button>
            </div>

            {resolvingClick && !selectedLocation ? (
              <div className="globe-card-loading">
                <Loader2 size={18} className="spin-icon accent-cyan" />
                <span>Identifying geographic coordinates...</span>
              </div>
            ) : (
              <>
                <h2 className="globe-card-title">{selectedLocation.name}</h2>
                <p className="muted-sm">{selectedLocation.display_name}</p>

                <div className="globe-coords-grid">
                  <div className="globe-coord-tile">
                    <span>Latitude</span>
                    <strong className="mono-sm">{selectedLocation.lat.toFixed(5)}°</strong>
                  </div>
                  <div className="globe-coord-tile">
                    <span>Longitude</span>
                    <strong className="mono-sm">{selectedLocation.lon.toFixed(5)}°</strong>
                  </div>
                </div>

                {selectedLocation.utm_zone_label && (
                  <p className="muted-sm" style={{ marginTop: 6 }}>
                    Projection: <strong>{selectedLocation.utm_zone_label}</strong> (EPSG:
                    {selectedLocation.utm_epsg})
                  </p>
                )}

                <MotionButton
                  variant="accent"
                  size="lg"
                  className="btn-full"
                  disabled={diving}
                  onClick={handleDiveToArea}
                >
                  {diving ? (
                    <>
                      <Loader2 size={16} className="spin-icon" />
                      Zooming to Satellite View...
                    </>
                  ) : (
                    <>
                      <Navigation size={16} />
                      Select This Area
                    </>
                  )}
                </MotionButton>
              </>
            )}
          </motion.aside>
        )}
      </AnimatePresence>

      {/* Bottom Controls & Hint */}
      <div className="globe-hud-bottom">
        <div className="globe-instruction-pill">
          <Compass size={14} className="accent-cyan" />
          <span>Click anywhere on the globe to explore. Drag to rotate, scroll to zoom.</span>
        </div>

        <div className="globe-bottom-right">
          {imageryMode === "osm-fallback" && (
            <span className="pill-tag pill-amber">OSM Fallback Tiles Active</span>
          )}
          <button
            type="button"
            className="globe-rotate-btn"
            onClick={() => setAutoRotate((r) => !r)}
            aria-label={autoRotate ? "Pause globe rotation" : "Resume globe rotation"}
          >
            {autoRotate ? <Pause size={13} /> : <Play size={13} />}
            <span>{autoRotate ? "Pause Orbit" : "Rotate Globe"}</span>
          </button>
        </div>
      </div>
    </div>
  );
}
