import { useReducedMotion } from "framer-motion";
import { Moon, RotateCcw, Settings, ShieldCheck, Sliders, Sun } from "lucide-react";
import { MotionButton, MotionCard } from "../components/ui/MotionPrimitives.jsx";

export default function SettingsView({
  theme,
  onToggleTheme,
  defaultBasemap,
  onChangeDefaultBasemap,
  defaultOpacity,
  onChangeDefaultOpacity,
  weights,
  onChangeWeights,
  growthProfile,
  onChangeGrowthProfile,
  customRate,
  onChangeCustomRate,
  onResetDefaults,
  onToast,
}) {
  const osReducedMotion = useReducedMotion();

  const totalW =
    weights.road_proximity +
    weights.urban_proximity +
    weights.landcover_suitability +
    weights.terrain_slope;
  const pct = (v) => (totalW > 0 ? Math.round((v / totalW) * 100) : 0);

  return (
    <div className="view-stack">
      <div className="two-col-equal">
        <MotionCard hover={false}>
          <div className="title-with-icon" style={{ marginBottom: 12 }}>
            <Settings size={18} className="accent-cyan" />
            <h3>Interface &amp; Map Preferences</h3>
          </div>

          <div className="setting-row">
            <div>
              <strong>Color Theme</strong>
              <p className="muted-sm">Dark GIS SaaS theme (default) or high-contrast Light mode.</p>
            </div>
            <MotionButton variant="secondary" size="md" onClick={onToggleTheme}>
              {theme === "dark" ? <Sun size={15} /> : <Moon size={15} />}
              {theme === "dark" ? "Switch to Light" : "Switch to Dark"}
            </MotionButton>
          </div>

          <div className="setting-row">
            <div>
              <strong>Default Basemap Tiles</strong>
              <p className="muted-sm">Used when opening the interactive GIS map workspace.</p>
            </div>
            <select
              value={defaultBasemap}
              onChange={(e) => onChangeDefaultBasemap(e.target.value)}
              className="select-sm"
            >
              <option value="satellite">Satellite (Esri)</option>
              <option value="dark">Dark GIS (OSM)</option>
              <option value="osm">Street Map (OSM)</option>
            </select>
          </div>

          <div className="setting-row-col">
            <div className="slider-head">
              <span>Default Land-Use Overlay Opacity</span>
              <strong>{Math.round(defaultOpacity * 100)}%</strong>
            </div>
            <input
              type="range"
              min="0.2"
              max="1"
              step="0.05"
              value={defaultOpacity}
              onChange={(e) => onChangeDefaultOpacity(Number(e.target.value))}
            />
          </div>

          <div className="disclaimer-box" style={{ marginTop: 14 }}>
            <ShieldCheck size={16} className="accent-teal shrink-0" />
            <div>
              <strong>Accessibility (prefers-reduced-motion):</strong>{" "}
              {osReducedMotion
                ? "Detected OS Reduced Motion ON — transitions and counters simplify automatically."
                : "Standard subtle UI motion active (automatically yields to OS reduced-motion preferences)."}
            </div>
          </div>
        </MotionCard>

        <MotionCard hover={false}>
          <div className="card-head-row" style={{ marginBottom: 12 }}>
            <div className="title-with-icon">
              <Sliders size={18} className="accent-teal" />
              <h3>Default GIS Suitability &amp; Growth Parameters</h3>
            </div>
            <MotionButton
              variant="ghost"
              size="sm"
              onClick={() => {
                onResetDefaults();
                onToast?.("info", "Restored default GIS weights and preferences.");
              }}
            >
              <RotateCcw size={13} /> Reset
            </MotionButton>
          </div>

          <div className="two-col-equal" style={{ marginBottom: 10 }}>
            <label className="field-label">
              Default Growth Scenario
              <select
                className="text-input"
                value={growthProfile}
                onChange={(e) => onChangeGrowthProfile(e.target.value)}
              >
                <option value="low">Low Growth</option>
                <option value="moderate">Moderate Growth</option>
                <option value="high">High Growth</option>
              </select>
            </label>
            <label className="field-label">
              Default Annual Rate (%/yr)
              <input
                type="number"
                min="0.1"
                max="15"
                step="0.1"
                className="text-input"
                value={customRate}
                onChange={(e) => onChangeCustomRate(Number(e.target.value))}
              />
            </label>
          </div>

          <div className="slider-head">
            <span>Road Proximity Weight</span>
            <strong>{pct(weights.road_proximity)}%</strong>
          </div>
          <input
            type="range"
            min="0"
            max="1"
            step="0.05"
            value={weights.road_proximity}
            onChange={(e) =>
              onChangeWeights({ ...weights, road_proximity: Number(e.target.value) })
            }
          />

          <div className="slider-head">
            <span>Existing Urban Proximity Weight</span>
            <strong>{pct(weights.urban_proximity)}%</strong>
          </div>
          <input
            type="range"
            min="0"
            max="1"
            step="0.05"
            value={weights.urban_proximity}
            onChange={(e) =>
              onChangeWeights({ ...weights, urban_proximity: Number(e.target.value) })
            }
          />

          <div className="slider-head">
            <span>Land-Cover Developability Weight</span>
            <strong>{pct(weights.landcover_suitability)}%</strong>
          </div>
          <input
            type="range"
            min="0"
            max="1"
            step="0.05"
            value={weights.landcover_suitability}
            onChange={(e) =>
              onChangeWeights({ ...weights, landcover_suitability: Number(e.target.value) })
            }
          />

          <div className="slider-head">
            <span>Terrain Slope (DEM) Weight</span>
            <strong>{pct(weights.terrain_slope)}%</strong>
          </div>
          <input
            type="range"
            min="0"
            max="1"
            step="0.05"
            value={weights.terrain_slope}
            onChange={(e) =>
              onChangeWeights({ ...weights, terrain_slope: Number(e.target.value) })
            }
          />

          <div className="two-col-equal" style={{ marginTop: 10 }}>
            <label className="field-label">
              Water Buffer Exclusion (m)
              <input
                type="number"
                min="0"
                max="300"
                step="10"
                className="text-input"
                value={weights.water_buffer_m}
                onChange={(e) =>
                  onChangeWeights({ ...weights, water_buffer_m: Number(e.target.value) })
                }
              />
            </label>
            <label className="field-label">
              Max Slope Exclusion (°)
              <input
                type="number"
                min="5"
                max="60"
                step="1"
                className="text-input"
                value={weights.max_slope_deg}
                onChange={(e) =>
                  onChangeWeights({ ...weights, max_slope_deg: Number(e.target.value) })
                }
              />
            </label>
          </div>
        </MotionCard>
      </div>
    </div>
  );
}
