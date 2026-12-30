import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { motion } from "framer-motion";
import L from "leaflet";
import "@geoman-io/leaflet-geoman-free";
import {
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Columns2,
  Crosshair,
  Edit3,
  Eye,
  EyeOff,
  Layers,
  Map as MapIcon,
  Maximize2,
  Minimize2,
  PenTool,
  RotateCcw,
  SlidersHorizontal,
  Trash2,
  X,
} from "lucide-react";
import { apiUrl, fetchAoiRasterGrid, fetchPointClassification } from "../services/api.js";
import { computeSphericalAreaKm2 } from "../utils/geoUtils.js";

const BASEMAPS = {
  satellite: {
    label: "Satellite (Esri)",
    url: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    attribution: "Tiles &copy; Esri",
    tileClass: "",
  },
  osm: {
    label: "Street Map (OSM)",
    url: "https://{s}.tile.openstreetmap.org/{x}/{y}/{z}.png".replace("{x}/{y}/{z}", "{z}/{x}/{y}"),
    attribution: "&copy; OpenStreetMap contributors",
    tileClass: "",
  },
  dark: {
    label: "Dark GIS (OSM)",
    url: "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png",
    attribution: "&copy; OpenStreetMap contributors",
    tileClass: "tiles-dark-osm",
  },
};

const EARTH_R = 6378137.0;

function lonLatToMercator(lon, lat) {
  const radLat = (Math.max(-85.0511, Math.min(85.0511, lat)) * Math.PI) / 180.0;
  const radLon = (lon * Math.PI) / 180.0;
  return [radLon * EARTH_R, Math.log(Math.tan(Math.PI / 4.0 + radLat / 2.0)) * EARTH_R];
}

function codeToCategoryKey(code) {
  if (!code || code === 0) return null;
  if (code === 50 || code === 51 || code === 52 || code === 53) return "built_up";
  if (code === 40) return "agriculture";
  if (code === 10 || code === 95) return "forest";
  if (code === 20) return "shrubland";
  if (code === 30 || code === 100) return "grassland";
  if (code === 70 || code === 80 || code === 90) return "water";
  return "bare";
}

function codeToDisplayInfo(code) {
  if (!code || code === 0) return null;
  if (code === 50) return { key: "built_up", name: "Built-up (Existing)", color: "#dc2626", isSimNew: false };
  if (code === 51 || code === 52 || code === 53) {
    return { key: "built_up", name: "Built-up (Simulated Expansion)", color: "#ef4444", isSimNew: true };
  }
  if (code === 40) return { key: "agriculture", name: "Agriculture / Cropland", color: "#eab308", isSimNew: false };
  if (code === 10 || code === 95) return { key: "forest", name: "Forest / Tree Cover", color: "#15803d", isSimNew: false };
  if (code === 20) return { key: "shrubland", name: "Shrubland", color: "#65a30d", isSimNew: false };
  if (code === 30 || code === 100) return { key: "grassland", name: "Grassland", color: "#84cc16", isSimNew: false };
  if (code === 70 || code === 80 || code === 90) return { key: "water", name: "Water Bodies", color: "#0284c7", isSimNew: false };
  return { key: "bare", name: "Bare / Open Land", color: "#94a3b8", isSimNew: false };
}

function buildRgbaLut(hiddenCategories) {
  const lut = new Uint8ClampedArray(256 * 4);
  const paint = (codes, key, rgba) => {
    if (hiddenCategories.has(key)) return;
    for (const c of codes) {
      const i = c * 4;
      lut[i] = rgba[0];
      lut[i + 1] = rgba[1];
      lut[i + 2] = rgba[2];
      lut[i + 3] = rgba[3];
    }
  };
  paint([50], "built_up", [185, 28, 28, 222]);
  paint([51, 52, 53], "built_up", [239, 68, 68, 242]);
  paint([40], "agriculture", [234, 179, 8, 208]);
  paint([10, 95], "forest", [21, 128, 61, 218]);
  paint([20], "shrubland", [101, 163, 13, 200]);
  paint([30, 100], "grassland", [132, 204, 22, 196]);
  paint([70, 80, 90], "water", [2, 132, 199, 218]);
  paint([60], "bare", [148, 163, 184, 195]);
  return lut;
}

async function decodeGzipUint8(b64) {
  if (!b64) return null;
  const bin = window.atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) {
    bytes[i] = bin.charCodeAt(i);
  }
  const ds = new DecompressionStream("gzip");
  const writer = ds.writable.getWriter();
  writer.write(bytes);
  writer.close();
  const buf = await new Response(ds.readable).arrayBuffer();
  return new Uint8Array(buf);
}

// Connected component BFS capped cleanly for 60 FPS hover or fast click area estimates
function traceLocalPatchIndices(arr, w, h, startR, startC, targetKey, maxRadiusPx = 12, maxCount = 350) {
  const visited = new Set();
  const queue = [[startR, startC]];
  const startIdx = startR * w + startC;
  visited.add(startIdx);
  const out = [startIdx];

  while (queue.length > 0 && out.length < maxCount) {
    const [r, c] = queue.shift();
    const neighbors = [
      [r - 1, c],
      [r + 1, c],
      [r, c - 1],
      [r, c + 1],
    ];
    for (const [nr, nc] of neighbors) {
      if (nr < 0 || nr >= h || nc < 0 || nc >= w) continue;
      if (Math.abs(nr - startR) > maxRadiusPx || Math.abs(nc - startC) > maxRadiusPx) continue;
      const nIdx = nr * w + nc;
      if (visited.has(nIdx)) continue;
      if (codeToCategoryKey(arr[nIdx]) === targetKey) {
        visited.add(nIdx);
        out.push(nIdx);
        queue.push([nr, nc]);
        if (out.length >= maxCount) break;
      }
    }
  }
  return out;
}

export default function MapView({
  focusTarget,
  confirmedAoi,
  baselineData = null,
  prediction,
  mapLayerMode = "predicted",
  onChangeMapLayerMode,
  isDrawing = false,
  isEditing = false,
  draftPolygon = null,
  clearDraftSignal = 0,
  onPolygonDraftChange,
  onDrawingStateChange,
  showFloatingPolygonTools = false,
  onStartDrawPolygon,
  onToggleEditPolygon,
  onDeleteDraftPolygon,
  onConfirmPolygon,
  busy = false,
  vectors,
  showVectors,
  onToggleVector,
  customOverlay,
  defaultBasemap = "satellite",
  defaultOpacity = 0.78,
  minHeight = 560,
  legendTitleOverride = null,
}) {
  const containerRef = useRef(null);
  const stageRef = useRef(null);
  const mapRef = useRef(null);
  const basemapRef = useRef(null);
  const draftLayerRef = useRef(null);
  const confirmedLayerRef = useRef(null);
  const fallbackOverlayRef = useRef(null);
  const roadsLayerRef = useRef(null);
  const waterLayerRef = useRef(null);

  // Synchronized Canvas Layer refs inside Leaflet overlayPane (classification + hover highlight)
  const rasterCanvasRef = useRef(null);
  const hoverCanvasRef = useRef(null);
  const canvasBoundsRef = useRef(null);

  const [basemap, setBasemap] = useState(BASEMAPS[defaultBasemap] ? defaultBasemap : "satellite");
  const [opacity, setOpacity] = useState(defaultOpacity);
  const [overlayVisible, setOverlayVisible] = useState(true);
  const [compareTimeMode, setCompareTimeMode] = useState("future"); // "baseline" | "future" | "compare"
  const [swipePct, setSwipePct] = useState(50);
  const [draggingSwipe, setDraggingSwipe] = useState(false);

  const [mapZoom, setMapZoom] = useState(14);
  const [rasterGrid, setRasterGrid] = useState(null); // { width, height, merc_bounds, leaflet_bounds, baseCodes, futureCodes, confCodes, meta... }
  const [rasterLoading, setRasterLoading] = useState(false);
  const [hiddenCategories, setHiddenCategories] = useState(() => new Set());
  const [hoverInfo, setHoverInfo] = useState(null); // { x, y, lat, lon, categoryName, color, status, year, confidence }
  const [inspectedPoint, setInspectedPoint] = useState(null);
  const [showLegendPanel, setShowLegendPanel] = useState(true);
  const [legendCollapsed, setLegendCollapsed] = useState(false);
  const [isFullscreen, setIsFullscreen] = useState(false);

  const onDraftRef = useRef(onPolygonDraftChange);
  const onDrawStateRef = useRef(onDrawingStateChange);

  useEffect(() => {
    onDraftRef.current = onPolygonDraftChange;
    onDrawStateRef.current = onDrawingStateChange;
  }, [onPolygonDraftChange, onDrawingStateChange]);

  useEffect(() => {
    if (BASEMAPS[defaultBasemap]) setBasemap(defaultBasemap);
  }, [defaultBasemap]);

  useEffect(() => {
    setOpacity(defaultOpacity);
  }, [defaultOpacity]);

  useEffect(() => {
    setInspectedPoint(null);
    setHoverInfo(null);
    if (prediction) {
      setCompareTimeMode(prediction.is_simulated ? "future" : "baseline");
    }
  }, [prediction?.prediction_id]);

  useEffect(() => {
    const onFs = () => {
      const fs = document.fullscreenElement === stageRef.current;
      setIsFullscreen(fs);
      setTimeout(() => mapRef.current?.invalidateSize({ animate: false }), 60);
    };
    document.addEventListener("fullscreenchange", onFs);
    return () => document.removeEventListener("fullscreenchange", onFs);
  }, []);

  // Resolve interactive raster grid request parameters (Baseline, Single-Year Prediction, Scenario Comparison)
  const rasterSourceCfg = useMemo(() => {
    if (!confirmedAoi) return null;
    if (customOverlay?.symbolQuery) {
      return {
        year: customOverlay.symbolQuery.year,
        profile: customOverlay.symbolQuery.profile || "moderate",
        scenario: customOverlay.symbolQuery.scenario || null,
        hasSim: Boolean(customOverlay.symbolQuery.hasSim ?? true),
        key: `${confirmedAoi.aoi_id}_${customOverlay.symbolQuery.year}_${customOverlay.symbolQuery.scenario || customOverlay.symbolQuery.profile || "mod"}`,
      };
    }
    if (customOverlay) {
      return null;
    }
    if (prediction) {
      const prof = prediction.prediction_details?.assumptions?.growth_profile?.toLowerCase() || "";
      const profileKey = prof.includes("low") ? "low" : prof.includes("high") ? "high" : "moderate";
      return {
        year: prediction.year,
        profile: profileKey,
        scenario: null,
        hasSim: Boolean(prediction.is_simulated),
        key: `${confirmedAoi.aoi_id}_${prediction.prediction_id || prediction.year}`,
      };
    }
    if (baselineData?.landuse || baselineData?.baseline_year) {
      const yr = baselineData.baseline_year || baselineData.landuse?.baseline_year;
      return {
        year: yr,
        profile: "moderate",
        scenario: null,
        hasSim: false,
        key: `${confirmedAoi.aoi_id}_base_${yr}`,
      };
    }
    return null;
  }, [confirmedAoi, customOverlay, prediction, baselineData]);

  const effectiveLayerMode = mapLayerMode === "symbols" ? "predicted" : mapLayerMode;
  const hasInteractiveRaster = Boolean(rasterSourceCfg && rasterGrid);
  const isClassificationView =
    (effectiveLayerMode === "predicted" || effectiveLayerMode === "baseline") &&
    (!customOverlay?.url || Boolean(customOverlay?.symbolQuery));
  const canCompareTime = Boolean(
    rasterSourceCfg?.hasSim || (prediction && prediction.is_simulated && rasterGrid?.futureCodes)
  );

  // Fetch & decode compressed indexed EPSG:3857 raster payload once per prediction/AOI
  useEffect(() => {
    if (!confirmedAoi || !rasterSourceCfg) {
      setRasterGrid(null);
      return;
    }
    let aborted = false;
    setRasterLoading(true);
    fetchAoiRasterGrid(confirmedAoi.aoi_id, {
      year: rasterSourceCfg.year,
      profile: rasterSourceCfg.profile,
      scenario: rasterSourceCfg.scenario,
    })
      .then(async (payload) => {
        const [baseCodes, futureCodes, confCodes] = await Promise.all([
          decodeGzipUint8(payload.baseline_codes_b64),
          payload.future_codes_b64 ? decodeGzipUint8(payload.future_codes_b64) : Promise.resolve(null),
          payload.confidence_b64 ? decodeGzipUint8(payload.confidence_b64) : Promise.resolve(null),
        ]);
        if (aborted) return;
        setRasterGrid({
          ...payload,
          baseCodes,
          futureCodes,
          confCodes,
        });
      })
      .catch(() => {
        if (!aborted) setRasterGrid(null);
      })
      .finally(() => {
        if (!aborted) setRasterLoading(false);
      });

    return () => {
      aborted = true;
    };
  }, [confirmedAoi, rasterSourceCfg?.key]);

  function emitDraftFromLayer(layer) {
    if (!onDraftRef.current) return;
    const gj = layer.toGeoJSON();
    const ring = gj?.geometry?.coordinates?.[0] || [];
    const areaKm2 = computeSphericalAreaKm2(ring);
    onDraftRef.current({ geojson: gj, areaKm2, dirty: true });
  }

  // Initialize Leaflet map + high-priority cyan AOI pane + synchronized canvas nodes
  useEffect(() => {
    if (!containerRef.current || mapRef.current) return undefined;

    const initialCenter = focusTarget
      ? [focusTarget.lat, focusTarget.lon]
      : confirmedAoi
      ? [confirmedAoi.center_lat, confirmedAoi.center_lon]
      : [20.0, 10.0];
    const initialZoom = focusTarget || confirmedAoi ? 13 : 2;

    const map = L.map(containerRef.current, {
      center: initialCenter,
      zoom: initialZoom,
      zoomControl: true,
    });
    setMapZoom(initialZoom);

    // Ensure confirmed cyan polygon always sits above land-use raster overlays
    if (!map.getPane("aoiBoundaryPane")) {
      const p = map.createPane("aoiBoundaryPane");
      p.style.zIndex = "460";
      p.style.pointerEvents = "none";
    }

    const initialCfg = BASEMAPS[basemap] || BASEMAPS.satellite;
    basemapRef.current = L.tileLayer(initialCfg.url, {
      attribution: initialCfg.attribution,
      maxZoom: 19,
      className: initialCfg.tileClass || "",
    }).addTo(map);

    map.pm.setGlobalOptions({ allowSelfIntersection: false });

    map.on("pm:create", (e) => {
      if (draftLayerRef.current) {
        map.removeLayer(draftLayerRef.current);
      }
      draftLayerRef.current = e.layer;
      e.layer.setStyle({
        color: "#22d3ee",
        weight: 2.5,
        dashArray: "6 4",
        fillColor: "#06b6d4",
        fillOpacity: 0.16,
      });
      e.layer.on("pm:edit", () => emitDraftFromLayer(e.layer));
      emitDraftFromLayer(e.layer);
      onDrawStateRef.current?.({ drawing: false, editing: false });
    });

    map.on("pm:drawend", () => {
      onDrawStateRef.current?.({ drawing: false });
    });

    map.on("zoomend", () => {
      setMapZoom(Math.round(map.getZoom()));
    });

    const ro = new ResizeObserver(() => {
      map.invalidateSize({ animate: false });
    });
    ro.observe(containerRef.current);

    mapRef.current = map;
    return () => {
      ro.disconnect();
      rasterCanvasRef.current?.remove();
      hoverCanvasRef.current?.remove();
      rasterCanvasRef.current = null;
      hoverCanvasRef.current = null;
      map.remove();
      mapRef.current = null;
    };
  }, []);

  // Draw / edit / clear Geoman polygon handlers
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    if (isDrawing) {
      if (draftLayerRef.current) draftLayerRef.current.pm?.disable();
      map.pm.enableDraw("Polygon", {
        snappable: true,
        finishOn: "dblclick",
        templineStyle: { color: "#22d3ee", weight: 2.5 },
        hintlineStyle: { color: "#22d3ee", dashArray: [5, 5] },
      });
    } else if (map.pm.globalDrawModeEnabled()) {
      map.pm.disableDraw("Polygon");
    }
  }, [isDrawing]);

  useEffect(() => {
    const layer = draftLayerRef.current;
    if (!layer || !layer.pm) return;
    if (isEditing) layer.pm.enable({ allowSelfIntersection: false });
    else layer.pm.disable();
  }, [isEditing]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !clearDraftSignal) return;
    if (draftLayerRef.current) {
      map.removeLayer(draftLayerRef.current);
      draftLayerRef.current = null;
    }
  }, [clearDraftSignal]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !focusTarget) return;
    map.flyTo([focusTarget.lat, focusTarget.lon], focusTarget.zoom || 13, { duration: 0.9 });
  }, [focusTarget]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    if (basemapRef.current) map.removeLayer(basemapRef.current);
    const cfg = BASEMAPS[basemap] || BASEMAPS.satellite;
    basemapRef.current = L.tileLayer(cfg.url, {
      attribution: cfg.attribution,
      maxZoom: 19,
      className: cfg.tileClass || "",
    }).addTo(map);
    basemapRef.current.bringToBack();
  }, [basemap]);

  // Confirmed cyan AOI polygon in high-zIndex pane strictly above raster overlay
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    if (confirmedLayerRef.current) {
      map.removeLayer(confirmedLayerRef.current);
      confirmedLayerRef.current = null;
    }
    if (!confirmedAoi?.geojson) return;

    if (draftLayerRef.current) {
      map.removeLayer(draftLayerRef.current);
      draftLayerRef.current = null;
    }

    const layer = L.geoJSON(confirmedAoi.geojson, {
      pane: "aoiBoundaryPane",
      interactive: false,
      style: {
        color: "#22d3ee",
        weight: 2.7,
        fillColor: "#06b6d4",
        fillOpacity: 0.02,
      },
    }).addTo(map);
    confirmedLayerRef.current = layer;
    map.fitBounds(layer.getBounds(), { padding: [28, 28] });
  }, [confirmedAoi]);

  // Helper computing exact raster column index of the vertical swipe divider
  const getSplitCol = useCallback(() => {
    const map = mapRef.current;
    if (!map || !rasterGrid) return null;
    const size = map.getSize();
    if (!size || size.x <= 0) return null;
    const splitX = (swipePct / 100) * size.x;
    const ll = map.containerPointToLatLng([splitX, size.y / 2]);
    const [mx] = lonLatToMercator(ll.lng, ll.lat);
    const [left, , right] = rasterGrid.merc_bounds;
    return Math.round(((mx - left) / (right - left)) * rasterGrid.width);
  }, [rasterGrid, swipePct]);

  // Paint Canvas ImageData directly from indexed codes + active category filters + swipe split
  const paintRasterCanvas = useCallback(() => {
    const canvas = rasterCanvasRef.current;
    const hCanvas = hoverCanvasRef.current;
    if (!canvas || !rasterGrid || !overlayVisible || !isClassificationView || effectiveLayerMode === "none") {
      if (canvas) canvas.style.display = "none";
      if (hCanvas) hCanvas.style.display = "none";
      return;
    }

    canvas.style.display = "block";
    canvas.style.opacity = String(opacity);
    canvas.style.imageRendering = mapZoom >= 15 ? "pixelated" : "auto";
    if (hCanvas) {
      hCanvas.style.display = "block";
      hCanvas.style.imageRendering = "pixelated";
    }

    const { width: w, height: h, baseCodes, futureCodes } = rasterGrid;
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
    }
    if (hCanvas && (hCanvas.width !== w || hCanvas.height !== h)) {
      hCanvas.width = w;
      hCanvas.height = h;
    }

    const ctx = canvas.getContext("2d");
    const imgData = ctx.createImageData(w, h);
    const out = imgData.data;
    const lut = buildRgbaLut(hiddenCategories);

    const isCompare = compareTimeMode === "compare" && Boolean(futureCodes);
    const useFutureWhole = (compareTimeMode === "future" || effectiveLayerMode === "predicted") && compareTimeMode !== "baseline" && Boolean(futureCodes);
    const splitCol = isCompare ? getSplitCol() : -1;

    if (isCompare) {
      for (let r = 0; r < h; r += 1) {
        const rowOffset = r * w;
        for (let c = 0; c < w; c += 1) {
          const idx = rowOffset + c;
          const code = c < splitCol ? baseCodes[idx] : futureCodes[idx];
          if (code === 0) continue;
          const li = code * 4;
          const oi = idx * 4;
          out[oi] = lut[li];
          out[oi + 1] = lut[li + 1];
          out[oi + 2] = lut[li + 2];
          out[oi + 3] = lut[li + 3];
        }
      }
    } else {
      const src = useFutureWhole ? futureCodes : baseCodes;
      const total = w * h;
      for (let i = 0; i < total; i += 1) {
        const code = src[i];
        if (code === 0) continue;
        const li = code * 4;
        const oi = i * 4;
        out[oi] = lut[li];
        out[oi + 1] = lut[li + 1];
        out[oi + 2] = lut[li + 2];
        out[oi + 3] = lut[li + 3];
      }
    }
    ctx.putImageData(imgData, 0, 0);
  }, [
    rasterGrid,
    overlayVisible,
    isClassificationView,
    effectiveLayerMode,
    opacity,
    mapZoom,
    hiddenCategories,
    compareTimeMode,
    getSplitCol,
  ]);

  // Attach & position Leaflet overlayPane canvases cleanly alongside Leaflet pan/zoom transitions
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return undefined;

    if (!rasterGrid || !isClassificationView || effectiveLayerMode === "none") {
      if (rasterCanvasRef.current) rasterCanvasRef.current.style.display = "none";
      if (hoverCanvasRef.current) hoverCanvasRef.current.style.display = "none";
      return undefined;
    }

    const overlayPane = map.getPane("overlayPane");
    if (!rasterCanvasRef.current) {
      const rc = document.createElement("canvas");
      rc.className = "leaflet-zoom-animated gis-raster-canvas";
      overlayPane.appendChild(rc);
      rasterCanvasRef.current = rc;
    }
    if (!hoverCanvasRef.current) {
      const hc = document.createElement("canvas");
      hc.className = "leaflet-zoom-animated gis-hover-canvas";
      overlayPane.appendChild(hc);
      hoverCanvasRef.current = hc;
    }

    const [[s, w], [n, e]] = rasterGrid.leaflet_bounds;
    canvasBoundsRef.current = L.latLngBounds([s, w], [n, e]);

    const positionCanvases = () => {
      const b = canvasBoundsRef.current;
      const rc = rasterCanvasRef.current;
      const hc = hoverCanvasRef.current;
      if (!b || !rc) return;
      const topLeft = map.latLngToLayerPoint(b.getNorthWest());
      const size = map.latLngToLayerPoint(b.getSouthEast())._subtract(topLeft);
      L.DomUtil.setPosition(rc, topLeft);
      rc.style.width = `${Math.max(1, size.x)}px`;
      rc.style.height = `${Math.max(1, size.y)}px`;
      if (hc) {
        L.DomUtil.setPosition(hc, topLeft);
        hc.style.width = `${Math.max(1, size.x)}px`;
        hc.style.height = `${Math.max(1, size.y)}px`;
      }
    };

    positionCanvases();
    paintRasterCanvas();

    const onZoomAnim = (ev) => {
      const b = canvasBoundsRef.current;
      const rc = rasterCanvasRef.current;
      const hc = hoverCanvasRef.current;
      if (!b || !rc) return;
      const scale = map.getZoomScale(ev.zoom);
      const offset = map._latLngBoundsToNewLayerBounds(b, ev.zoom, ev.center).min;
      L.DomUtil.setTransform(rc, offset, scale);
      if (hc) L.DomUtil.setTransform(hc, offset, scale);
    };
    const onMoveEnd = () => {
      positionCanvases();
      if (compareTimeMode === "compare") paintRasterCanvas();
    };

    const onMove = () => {
      if (compareTimeMode === "compare") paintRasterCanvas();
    };

    map.on("zoomanim", onZoomAnim);
    map.on("viewreset", positionCanvases);
    map.on("zoomend", onMoveEnd);
    map.on("move", onMove);
    return () => {
      map.off("zoomanim", onZoomAnim);
      map.off("viewreset", positionCanvases);
      map.off("zoomend", onMoveEnd);
      map.off("move", onMove);
    };
  }, [rasterGrid, isClassificationView, effectiveLayerMode, compareTimeMode, paintRasterCanvas]);

  useEffect(() => {
    paintRasterCanvas();
  }, [paintRasterCanvas]);

  // Fallback PNG ImageOverlay ONLY for Suitability Heatmap or Timeline historical PNGs
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    if (fallbackOverlayRef.current) {
      map.removeLayer(fallbackOverlayRef.current);
      fallbackOverlayRef.current = null;
    }
    if (!overlayVisible || effectiveLayerMode === "none" || isClassificationView) return;

    let overlayInfo = null;
    let tag = prediction?.prediction_id || "ov";
    if (customOverlay?.url && customOverlay?.bounds) {
      overlayInfo = customOverlay;
      tag = customOverlay.cacheTag || "custom";
    } else if (prediction && effectiveLayerMode === "suitability") {
      overlayInfo = prediction.suitability_overlay;
    }

    if (overlayInfo) {
      fallbackOverlayRef.current = L.imageOverlay(
        `${apiUrl(overlayInfo.url)}?t=${tag}`,
        overlayInfo.bounds,
        { opacity }
      ).addTo(map);
    }
  }, [customOverlay, prediction, effectiveLayerMode, isClassificationView, overlayVisible, opacity]);

  // 60 FPS Mousemove Hover Pixel/Region Highlight + Tooltip
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return undefined;

    const clearHover = () => {
      setHoverInfo(null);
      const hc = hoverCanvasRef.current;
      if (hc) {
        const ctx = hc.getContext("2d");
        ctx.clearRect(0, 0, hc.width, hc.height);
      }
    };

    const onMouseMove = (e) => {
      if (isDrawing || isEditing || draggingSwipe || !rasterGrid || !overlayVisible || !isClassificationView) {
        clearHover();
        return;
      }
      const [left, bottom, right, top] = rasterGrid.merc_bounds;
      const [mx, my] = lonLatToMercator(e.latlng.lng, e.latlng.lat);
      const col = Math.floor(((mx - left) / (right - left)) * rasterGrid.width);
      const row = Math.floor(((top - my) / (top - bottom)) * rasterGrid.height);
      if (col < 0 || col >= rasterGrid.width || row < 0 || row >= rasterGrid.height) {
        clearHover();
        return;
      }

      const splitCol = compareTimeMode === "compare" ? getSplitCol() : -1;
      const onBaselineSide =
        compareTimeMode === "baseline" ||
        effectiveLayerMode === "baseline" ||
        (compareTimeMode === "compare" && splitCol !== null && col < splitCol) ||
        !rasterGrid.futureCodes;

      const idx = row * rasterGrid.width + col;
      const activeArr = onBaselineSide ? rasterGrid.baseCodes : rasterGrid.futureCodes;
      const code = activeArr[idx];
      const info = codeToDisplayInfo(code);
      if (!info || hiddenCategories.has(info.key)) {
        clearHover();
        return;
      }

      // Highlight the hovered local region patch on hoverCanvasRef subtly
      const hc = hoverCanvasRef.current;
      if (hc) {
        const ctx = hc.getContext("2d");
        ctx.clearRect(0, 0, hc.width, hc.height);
        const patch = traceLocalPatchIndices(activeArr, rasterGrid.width, rasterGrid.height, row, col, info.key, 9, 240);
        ctx.fillStyle = "rgba(255, 255, 255, 0.36)";
        for (const pIdx of patch) {
          const pr = Math.floor(pIdx / rasterGrid.width);
          const pc = pIdx % rasterGrid.width;
          ctx.fillRect(pc, pr, 1, 1);
        }
        ctx.fillStyle = "rgba(34, 211, 238, 0.9)";
        ctx.fillRect(col, row, 1, 1);
      }

      const confPct =
        onBaselineSide && rasterGrid.confCodes && rasterGrid.confCodes[idx] <= 100
          ? rasterGrid.confCodes[idx]
          : null;

      setHoverInfo({
        x: e.containerPoint.x,
        y: e.containerPoint.y,
        lat: e.latlng.lat,
        lon: e.latlng.lng,
        categoryName: info.name,
        color: info.color,
        status: onBaselineSide
          ? `${rasterGrid.baseline_year} Observed Baseline`
          : info.isSimNew
          ? `Simulated Expansion (${rasterGrid.target_year})`
          : `${rasterGrid.target_year} Projected Land Cover`,
        year: onBaselineSide ? rasterGrid.baseline_year : rasterGrid.target_year,
        confidence: confPct,
      });
    };

    map.on("mousemove", onMouseMove);
    map.on("mouseout", clearHover);
    return () => {
      map.off("mousemove", onMouseMove);
      map.off("mouseout", clearHover);
    };
  }, [
    isDrawing,
    isEditing,
    draggingSwipe,
    rasterGrid,
    overlayVisible,
    isClassificationView,
    effectiveLayerMode,
    compareTimeMode,
    hiddenCategories,
    getSplitCol,
  ]);

  // Click-to-Inspect Land-Use Area Details (from exact raster arrays + local patch area estimate)
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return undefined;

    const onMapClick = async (e) => {
      if (isDrawing || isEditing || !confirmedAoi) return;
      if (rasterGrid && isClassificationView && overlayVisible) {
        const [left, bottom, right, top] = rasterGrid.merc_bounds;
        const [mx, my] = lonLatToMercator(e.latlng.lng, e.latlng.lat);
        const col = Math.floor(((mx - left) / (right - left)) * rasterGrid.width);
        const row = Math.floor(((top - my) / (top - bottom)) * rasterGrid.height);
        if (col < 0 || col >= rasterGrid.width || row < 0 || row >= rasterGrid.height) return;

        const splitCol = compareTimeMode === "compare" ? getSplitCol() : -1;
        const onBaselineSide =
          compareTimeMode === "baseline" ||
          effectiveLayerMode === "baseline" ||
          (compareTimeMode === "compare" && splitCol !== null && col < splitCol) ||
          !rasterGrid.futureCodes;

        const idx = row * rasterGrid.width + col;
        const activeArr = onBaselineSide ? rasterGrid.baseCodes : rasterGrid.futureCodes;
        const bCode = rasterGrid.baseCodes[idx];
        const sCode = rasterGrid.futureCodes ? rasterGrid.futureCodes[idx] : bCode;
        const code = onBaselineSide ? bCode : sCode;

        if (code === 0) {
          setInspectedPoint({
            lat: e.latlng.lat,
            lon: e.latlng.lng,
            utm_epsg: confirmedAoi.utm_epsg,
            label: "Missing / Unclassified Pixel",
            color: "#64748b",
            status: "No Valid Classification",
            year: onBaselineSide ? rasterGrid.baseline_year : rasterGrid.target_year,
            source: rasterGrid.baseline_source,
            note: "Outside polygon mask or cloud-masked NoData pixel.",
          });
          return;
        }

        const info = codeToDisplayInfo(code);
        const bInfo = codeToDisplayInfo(bCode);
        const sInfo = codeToDisplayInfo(sCode);
        const patch = traceLocalPatchIndices(
          activeArr,
          rasterGrid.width,
          rasterGrid.height,
          row,
          col,
          info.key,
          65,
          9000
        );
        const pxM2 = rasterGrid.display_pixel_area_m2 || 100.0;
        const patchKm2 = Number(((patch.length * pxM2) / 1_000_000.0).toFixed(4));
        const confVal =
          rasterGrid.confCodes && rasterGrid.confCodes[idx] <= 100
            ? rasterGrid.confCodes[idx]
            : null;

        setInspectedPoint({
          lat: e.latlng.lat,
          lon: e.latlng.lng,
          utm_epsg: confirmedAoi.utm_epsg,
          label: info.name,
          color: info.color,
          status: onBaselineSide
            ? `${rasterGrid.baseline_year} Observed Baseline`
            : info.isSimNew
            ? `Simulated Future Expansion (${rasterGrid.target_year})`
            : `${rasterGrid.target_year} Projected Land Cover`,
          year: onBaselineSide ? rasterGrid.baseline_year : rasterGrid.target_year,
          baselineLabel: bInfo?.name,
          simLabel: sInfo?.name,
          changed: !onBaselineSide && rasterGrid.futureCodes && bInfo?.key !== sInfo?.key,
          isNewExpansion: info.isSimNew && !onBaselineSide,
          rawCode: code,
          pixelAreaM2: pxM2,
          patchAreaKm2: patchKm2,
          patchPixels: patch.length,
          resolutionM: rasterGrid.native_resolution_m,
          confidencePct: confVal,
          source: rasterGrid.baseline_source,
        });
        return;
      }

      // Suitability or Custom PNG fallback pixel lookup
      if (effectiveLayerMode === "suitability" && rasterSourceCfg) {
        try {
          const res = await fetchPointClassification(confirmedAoi.aoi_id, {
            lat: e.latlng.lat,
            lon: e.latlng.lng,
            year: rasterSourceCfg.year,
            profile: rasterSourceCfg.profile,
          });
          if (!res.inside_polygon) return;
          setInspectedPoint({
            lat: res.lat,
            lon: res.lon,
            utm_epsg: res.utm_epsg,
            label: res.sim_label || res.baseline_label,
            color: "#06b6d4",
            status: `Inspecting Location (${res.target_year})`,
            year: res.target_year,
            rawCode: res.sim_raw_code,
            pixelAreaM2: 100,
            resolutionM: 10,
            source: res.baseline_source,
          });
        } catch {
          // ignore outside
        }
      }
    };

    map.on("click", onMapClick);
    return () => {
      map.off("click", onMapClick);
    };
  }, [
    isDrawing,
    isEditing,
    confirmedAoi,
    rasterGrid,
    isClassificationView,
    overlayVisible,
    effectiveLayerMode,
    compareTimeMode,
    rasterSourceCfg,
    getSplitCol,
  ]);

  // Swipe Slider Drag Handlers
  useEffect(() => {
    if (!draggingSwipe) return undefined;
    const handleMove = (clientX) => {
      const el = stageRef.current;
      if (!el) return;
      const rect = el.getBoundingClientRect();
      if (rect.width <= 0) return;
      const pct = Math.max(6, Math.min(94, ((clientX - rect.left) / rect.width) * 100));
      setSwipePct(Number(pct.toFixed(1)));
    };
    const onMouseMove = (e) => handleMove(e.clientX);
    const onTouchMove = (e) => {
      if (e.touches?.[0]) handleMove(e.touches[0].clientX);
    };
    const onUp = () => setDraggingSwipe(false);
    window.addEventListener("mousemove", onMouseMove);
    window.addEventListener("touchmove", onTouchMove, { passive: true });
    window.addEventListener("mouseup", onUp);
    window.addEventListener("touchend", onUp);
    return () => {
      window.removeEventListener("mousemove", onMouseMove);
      window.removeEventListener("touchmove", onTouchMove);
      window.removeEventListener("mouseup", onUp);
      window.removeEventListener("touchend", onUp);
    };
  }, [draggingSwipe]);

  // Vector roads & water layers
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    if (roadsLayerRef.current) {
      map.removeLayer(roadsLayerRef.current);
      roadsLayerRef.current = null;
    }
    if (showVectors?.roads && vectors?.roads?.features?.length) {
      roadsLayerRef.current = L.geoJSON(vectors.roads, {
        style: { color: "#facc15", weight: 1.4, opacity: 0.85 },
      }).addTo(map);
    }
    if (waterLayerRef.current) {
      map.removeLayer(waterLayerRef.current);
      waterLayerRef.current = null;
    }
    if (showVectors?.water && vectors?.water?.features?.length) {
      waterLayerRef.current = L.geoJSON(vectors.water, {
        style: { color: "#0284c7", weight: 1.8, fillColor: "#38bdf8", fillOpacity: 0.45 },
      }).addTo(map);
    }
  }, [showVectors, vectors]);

  function toggleCategoryFilter(catKey) {
    setHiddenCategories((prev) => {
      const next = new Set(prev);
      if (next.has(catKey)) next.delete(catKey);
      else next.add(catKey);
      return next;
    });
  }

  function handleResetMapView() {
    const map = mapRef.current;
    if (!map) return;
    if (confirmedLayerRef.current) {
      map.fitBounds(confirmedLayerRef.current.getBounds(), { padding: [28, 28] });
    } else if (focusTarget) {
      map.setView([focusTarget.lat, focusTarget.lon], focusTarget.zoom || 13);
    }
  }

  function handleToggleFullscreen() {
    const el = stageRef.current;
    if (!el) return;
    if (document.fullscreenElement === el) {
      document.exitFullscreen?.();
    } else {
      el.requestFullscreen?.();
    }
  }

  const baseYearNum =
    rasterGrid?.baseline_year ||
    prediction?.baseline_year ||
    baselineData?.baseline_year ||
    2026;
  const targetYearNum =
    rasterGrid?.target_year ||
    prediction?.year ||
    rasterSourceCfg?.year ||
    baseYearNum;

  const tabs = rasterSourceCfg
    ? [
        { id: "predicted", label: "Land-Use Colour Map", icon: Layers, disabled: false },
        ...(prediction && !customOverlay
          ? [{ id: "suitability", label: "Suitability", icon: null, disabled: false }]
          : []),
        { id: "none", label: "Boundary", icon: null, disabled: false },
      ]
    : [
        {
          id: "predicted",
          label: customOverlay
            ? customOverlay.label || "Active Layer"
            : prediction
            ? `Simulated ${prediction.year}`
            : "Colour Map",
          disabled: !prediction && !customOverlay,
        },
        ...(customOverlay || !prediction
          ? []
          : [
              { id: "baseline", label: `Baseline (${baseYearNum})`, disabled: false },
              { id: "suitability", label: "Suitability", disabled: false },
            ]),
        { id: "none", label: "Boundary", disabled: false },
      ];

  const legendRows = useMemo(() => {
    if (rasterGrid) {
      return compareTimeMode === "baseline" || effectiveLayerMode === "baseline"
        ? rasterGrid.baseline_legend || []
        : rasterGrid.future_legend || rasterGrid.baseline_legend || [];
    }
    if (prediction?.landuse_summary) {
      const src =
        compareTimeMode === "baseline"
          ? prediction.landuse_summary.baseline
          : prediction.landuse_summary.predicted;
      return (src || []).map((c) => ({
        key: c.key,
        name: c.label,
        area_km2: c.area_km2,
        percent: c.percent,
        color: c.color,
      }));
    }
    return [];
  }, [rasterGrid, prediction, compareTimeMode, effectiveLayerMode]);

  const showLandLegend =
    showLegendPanel &&
    overlayVisible &&
    isClassificationView &&
    (legendRows.length > 0 || Boolean(customOverlay));

  return (
    <div className="saas-card map-card">
      <div className="map-toolbar">
        <div className="layer-pills" role="tablist" aria-label="Map visualization layers">
          {tabs.map((tab) => {
            const active = effectiveLayerMode === tab.id;
            const TabIcon = tab.icon;
            return (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={active}
                disabled={tab.disabled}
                onClick={() => onChangeMapLayerMode(tab.id)}
                className={`pill-btn ${active ? "active" : ""}`}
              >
                {active && (
                  <motion.span
                    layoutId="map-layer-tab-bg"
                    className="pill-active-bg"
                    transition={{ type: "spring", stiffness: 420, damping: 32 }}
                  />
                )}
                <span className="pill-btn-text">
                  {TabIcon && <TabIcon size={13} />}
                  {tab.label}
                </span>
              </button>
            );
          })}
        </div>

        <div className="map-right-tools">
          {/* Baseline / Target Year / Compare Both Switcher */}
          {canCompareTime && isClassificationView && (
            <div className="compare-time-pills" role="group" aria-label="Timeframe comparison">
              <button
                type="button"
                className={`cmp-pill-btn ${compareTimeMode === "baseline" ? "active" : ""}`}
                onClick={() => setCompareTimeMode("baseline")}
              >
                {baseYearNum} Baseline
              </button>
              <button
                type="button"
                className={`cmp-pill-btn ${compareTimeMode === "future" ? "active" : ""}`}
                onClick={() => setCompareTimeMode("future")}
              >
                {targetYearNum} Future
              </button>
              <button
                type="button"
                className={`cmp-pill-btn ${compareTimeMode === "compare" ? "active" : ""}`}
                onClick={() => setCompareTimeMode("compare")}
              >
                <Columns2 size={12} />
                Compare Both
              </button>
            </div>
          )}

          {onToggleVector && (
            <>
              <label className="toggle-inline">
                <input
                  type="checkbox"
                  checked={Boolean(showVectors?.roads)}
                  onChange={() => onToggleVector("roads")}
                  disabled={!confirmedAoi}
                />
                <span>Roads</span>
              </label>
              <label className="toggle-inline">
                <input
                  type="checkbox"
                  checked={Boolean(showVectors?.water)}
                  onChange={() => onToggleVector("water")}
                  disabled={!confirmedAoi}
                />
                <span>Water</span>
              </label>
            </>
          )}

          <div className="basemap-select-wrap">
            <MapIcon size={14} className="accent-cyan" />
            <select
              aria-label="Basemap layer"
              value={basemap}
              onChange={(e) => setBasemap(e.target.value)}
              className="select-sm"
            >
              {Object.entries(BASEMAPS).map(([id, cfg]) => (
                <option key={id} value={id}>
                  {cfg.label}
                </option>
              ))}
            </select>
          </div>

          {effectiveLayerMode !== "none" && (
            <>
              <button
                type="button"
                className={`mini-action-btn ${overlayVisible ? "mini-action-accent" : ""}`}
                onClick={() => setOverlayVisible((v) => !v)}
                title={overlayVisible ? "Hide colour overlay" : "Show colour overlay"}
              >
                {overlayVisible ? <Eye size={13} /> : <EyeOff size={13} />}
              </button>
              <label className="opacity-slider" title="Classification overlay opacity (0% - 100%)">
                <SlidersHorizontal size={13} className="accent-teal" />
                <span>{Math.round(opacity * 100)}%</span>
                <input
                  type="range"
                  min="0"
                  max="1"
                  step="0.05"
                  value={opacity}
                  onChange={(e) => setOpacity(Number(e.target.value))}
                />
              </label>
            </>
          )}

          {isClassificationView && (
            <button
              type="button"
              className={`mini-action-btn ${showLegendPanel ? "mini-action-accent" : ""}`}
              onClick={() => setShowLegendPanel((s) => !s)}
              title="Toggle Category Filter Legend"
            >
              Legend
            </button>
          )}
          <button
            type="button"
            className="mini-action-btn"
            onClick={handleResetMapView}
            title="Reset map zoom to confirmed boundary"
            aria-label="Reset map view"
          >
            <Crosshair size={13} />
          </button>
          <button
            type="button"
            className="mini-action-btn"
            onClick={handleToggleFullscreen}
            title={isFullscreen ? "Exit Fullscreen" : "Fullscreen Map"}
            aria-label="Toggle Fullscreen Map"
          >
            {isFullscreen ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
          </button>
        </div>
      </div>

      <div ref={stageRef} className={`map-stage ${isFullscreen ? "is-fullscreen" : ""}`}>
        <div
          ref={containerRef}
          className="leaflet-canvas"
          style={{ height: isFullscreen ? "100vh" : minHeight }}
        />

        {/* 60-FPS Interactive Hover Floating Tooltip (Zero Markers/Icons) */}
        {hoverInfo && !draggingSwipe && (
          <div
            className="raster-hover-tooltip"
            style={{
              left: Math.min((stageRef.current?.clientWidth || 600) - 220, hoverInfo.x + 14),
              top: Math.max(10, hoverInfo.y - 68),
            }}
          >
            <div className="rht-title">
              <span className="swatch" style={{ backgroundColor: hoverInfo.color }} />
              <strong>{hoverInfo.categoryName}</strong>
            </div>
            <div className="rht-meta">
              <span>{hoverInfo.status}</span>
              <span className="mono-sm">
                {hoverInfo.lat.toFixed(5)}°, {hoverInfo.lon.toFixed(5)}°
              </span>
              {hoverInfo.confidence !== null && (
                <span>Confidence: {hoverInfo.confidence}%</span>
              )}
            </div>
          </div>
        )}

        {/* Interactive Swipe Divider Overlay in Compare Both mode */}
        {canCompareTime && compareTimeMode === "compare" && isClassificationView && hasInteractiveRaster && (
          <>
            <div
              className="swipe-curtain-line"
              style={{ left: `${swipePct}%` }}
              onMouseDown={() => setDraggingSwipe(true)}
              onTouchStart={() => setDraggingSwipe(true)}
              role="slider"
              aria-label="Swipe baseline vs future comparison slider"
              aria-valuemin={6}
              aria-valuemax={94}
              aria-valuenow={Math.round(swipePct)}
              tabIndex={0}
            >
              <div className="swipe-handle-knob">
                <span>◀ ▶</span>
              </div>
            </div>
            <div className="swipe-side-badge left">
              <span>{baseYearNum} Baseline</span>
            </div>
            <div className="swipe-side-badge right">
              <span>{targetYearNum} Simulated</span>
            </div>
          </>
        )}

        {/* Floating Polygon Drawing Toolbar */}
        {showFloatingPolygonTools && (
          <div className="floating-poly-toolbar" role="toolbar" aria-label="Polygon drawing controls">
            <button
              type="button"
              onClick={onStartDrawPolygon}
              disabled={busy}
              className={`fpoly-btn ${isDrawing ? "is-active" : ""}`}
            >
              <PenTool size={14} />
              <span>{isDrawing ? "Drawing..." : "Draw Polygon"}</span>
            </button>
            <button
              type="button"
              onClick={onToggleEditPolygon}
              disabled={busy || !draftPolygon}
              className={`fpoly-btn ${isEditing ? "is-active" : ""}`}
            >
              <Edit3 size={14} />
              <span>{isEditing ? "Done Edit" : "Edit Polygon"}</span>
            </button>
            <button
              type="button"
              onClick={onDeleteDraftPolygon}
              disabled={busy || !draftPolygon}
              className="fpoly-btn"
            >
              <Trash2 size={14} />
              <span>Delete Polygon</span>
            </button>
            <button
              type="button"
              onClick={() => {
                onDeleteDraftPolygon?.();
                setTimeout(() => onStartDrawPolygon?.(), 60);
              }}
              disabled={busy}
              className="fpoly-btn"
            >
              <RotateCcw size={14} />
              <span>Redraw</span>
            </button>
            <button
              type="button"
              onClick={onConfirmPolygon}
              disabled={busy || !draftPolygon}
              className="fpoly-btn is-confirm"
            >
              <CheckCircle2 size={14} />
              <span>Confirm Area</span>
            </button>
          </div>
        )}

        {isDrawing && (
          <div className="map-floating-status" style={showFloatingPolygonTools ? { top: 60 } : undefined}>
            <Eye size={14} />
            <span>
              Click points on the satellite map to trace your boundary, then double-click or click
              the first vertex to close.
            </span>
          </div>
        )}

        {/* Click-to-Inspect Raster Location Panel (Swatch + Exact Raster Stats, Zero Icons) */}
        {inspectedPoint && (
          <div className="symbol-inspector-card" role="dialog" aria-label="Classified raster pixel details">
            <div className="inspector-head">
              <div className="title-with-icon">
                <span className="swatch" style={{ backgroundColor: inspectedPoint.color || "#94a3b8" }} />
                <strong>{inspectedPoint.label}</strong>
              </div>
              <button
                type="button"
                className="icon-btn"
                onClick={() => setInspectedPoint(null)}
                aria-label="Close pixel inspection panel"
              >
                <X size={14} />
              </button>
            </div>
            <span
              className={`pill-tag ${
                inspectedPoint.isNewExpansion ? "pill-amber" : "pill-cyan"
              }`}
            >
              {inspectedPoint.status}
            </span>
            <div className="inspector-rows">
              <div>
                <span>Selected Year</span>
                <strong>{inspectedPoint.year}</strong>
              </div>
              <div>
                <span>Coordinates</span>
                <strong className="mono-sm">
                  {inspectedPoint.lat.toFixed(5)}°, {inspectedPoint.lon.toFixed(5)}°
                </strong>
              </div>
              {inspectedPoint.patchAreaKm2 !== undefined && (
                <div>
                  <span>Local Patch Area</span>
                  <strong>
                    ~{inspectedPoint.patchAreaKm2} km² ({inspectedPoint.pixelAreaM2} m²/px)
                  </strong>
                </div>
              )}
              {inspectedPoint.confidencePct !== null && inspectedPoint.confidencePct !== undefined && (
                <div>
                  <span>Confidence</span>
                  <strong>{inspectedPoint.confidencePct}%</strong>
                </div>
              )}
              {inspectedPoint.changed && (
                <div>
                  <span>Land Transition</span>
                  <strong>
                    {inspectedPoint.baselineLabel} → {inspectedPoint.simLabel}
                  </strong>
                </div>
              )}
              {inspectedPoint.source && (
                <div>
                  <span>Source</span>
                  <strong>{inspectedPoint.source}</strong>
                </div>
              )}
            </div>
            <p className="inspector-note">
              {inspectedPoint.note ||
                `Derived from ${inspectedPoint.resolutionM || 10} m classified raster inside your confirmed polygon (not parcel ownership).`}
            </p>
          </div>
        )}

        {/* Collapsible Colour-Based Interactive Category Filter Legend */}
        {showLandLegend && (
          <div className={`map-legend symbol-legend ${legendCollapsed ? "is-collapsed" : ""}`}>
            <button
              type="button"
              className="legend-collapse-btn"
              onClick={() => setLegendCollapsed((c) => !c)}
              aria-expanded={!legendCollapsed}
            >
              <span className="title-with-icon">
                <Layers size={13} className="accent-cyan" />
                <span>
                  {legendTitleOverride ||
                    (compareTimeMode === "baseline"
                      ? `Land Cover — ${baseYearNum} Baseline`
                      : compareTimeMode === "compare"
                      ? `Swipe: ${baseYearNum} | ${targetYearNum}`
                      : `Land Cover — ${targetYearNum}`)}
                </span>
              </span>
              {legendCollapsed ? <ChevronDown size={14} /> : <ChevronUp size={14} />}
            </button>

            {!legendCollapsed && (
              <>
                <div className="symbol-legend-list">
                  {legendRows.map((row) => {
                    const catKey = row.key;
                    const isHidden = hiddenCategories.has(catKey);
                    return (
                      <button
                        key={catKey || row.name}
                        type="button"
                        onClick={() => catKey && toggleCategoryFilter(catKey)}
                        className={`symbol-legend-row legend-filter-row ${isHidden ? "is-muted" : ""}`}
                        title={isHidden ? `Show ${row.name}` : `Hide ${row.name}`}
                      >
                        <span
                          className="swatch-mini"
                          style={{ backgroundColor: row.color || "#64748b", opacity: isHidden ? 0.3 : 1 }}
                        />
                        <span className="symbol-legend-name">{row.name}</span>
                        <span className="symbol-legend-metrics tabular-nums">
                          {Number(row.area_km2).toFixed(2)} km² ({row.percent}%)
                        </span>
                        <span className="legend-eye-icon">
                          {isHidden ? <EyeOff size={12} /> : <Eye size={12} />}
                        </span>
                      </button>
                    );
                  })}
                </div>

                {hiddenCategories.size > 0 && (
                  <button
                    type="button"
                    className="legend-reset-btn"
                    onClick={() => setHiddenCategories(new Set())}
                  >
                    Reset Category Filters ({hiddenCategories.size} hidden)
                  </button>
                )}

                {rasterGrid && (
                  <div className="symbol-lod-footer">
                    <span>
                      {rasterLoading
                        ? "Loading interactive raster..."
                        : `Z${mapZoom} • ${rasterGrid.native_resolution_m}m raster (${rasterGrid.width}×${rasterGrid.height}) • Click any region to inspect`}
                    </span>
                  </div>
                )}
              </>
            )}
          </div>
        )}

        {prediction && effectiveLayerMode === "suitability" && overlayVisible && (
          <div className="map-legend">
            <h4>Development Suitability</h4>
            <div className="gradient-bar" />
            <div className="gradient-labels">
              <span>Low (0.0)</span>
              <span>Moderate</span>
              <span>High (1.0)</span>
            </div>
            <p className="legend-note">Water, buffers &amp; steep slopes excluded</p>
          </div>
        )}
      </div>
    </div>
  );
}
