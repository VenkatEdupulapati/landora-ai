/**
 * Compute geodesic polygon area in square kilometres for a WGS84 ring [[lon, lat], ...].
 */
export function computeSphericalAreaKm2(ringCoords) {
  if (!Array.isArray(ringCoords) || ringCoords.length < 3) return 0;
  const EARTH_RADIUS_M = 6378137;
  const toRad = (deg) => (deg * Math.PI) / 180;

  let total = 0;
  const pts = ringCoords;
  const len = pts.length;
  for (let i = 0; i < len; i += 1) {
    const [lon1, lat1] = pts[i];
    const [lon2, lat2] = pts[(i + 1) % len];
    total +=
      toRad(lon2 - lon1) *
      (2 + Math.sin(toRad(lat1)) + Math.sin(toRad(lat2)));
  }
  const areaM2 = Math.abs((total * EARTH_RADIUS_M * EARTH_RADIUS_M) / 2);
  return Number((areaM2 / 1_000_000).toFixed(4));
}

export function extractRingCoords(geojson) {
  if (!geojson) return [];
  const feat =
    geojson.type === "FeatureCollection" ? geojson.features?.[0] : geojson;
  const geom = feat?.geometry || geojson;
  if (geom?.type === "Polygon" && Array.isArray(geom.coordinates?.[0])) {
    return geom.coordinates[0];
  }
  return [];
}
