import { AnimatePresence, motion } from "framer-motion";
import {
  BarChart3,
  Clock,
  Compass,
  Database,
  FileBarChart2,
  GitCompareArrows,
  Globe2,
  MapPinned,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Settings,
  Sun,
  TrendingUp,
  X,
} from "lucide-react";
import { PAGE_EASE } from "./ui/MotionPrimitives.jsx";

export const NAV_ITEMS = [
  { id: "globe", label: "3D Earth Globe", icon: Globe2, badge: "3D" },
  { id: "map", label: "Satellite Map & AOI", icon: MapPinned, badge: null },
  { id: "simulation", label: "Urban Growth Simulation", icon: TrendingUp, badge: null },
  { id: "analytics", label: "Analytics & Insights", icon: BarChart3, badge: "Charts" },
  { id: "historical", label: "Historical Analysis", icon: Clock, badge: "16–26" },
  { id: "comparison", label: "Scenario Comparison", icon: GitCompareArrows, badge: null },
  { id: "reports", label: "Reports", icon: FileBarChart2, badge: null },
  { id: "data-sources", label: "Data Sources", icon: Database, badge: null },
  { id: "settings", label: "Settings", icon: Settings, badge: null },
];

export default function Sidebar({
  activeView,
  onSelectView,
  collapsed,
  onToggleCollapse,
  mobileOpen,
  onCloseMobile,
  theme,
  onToggleTheme,
  health,
  confirmedAoi,
}) {
  function handlePick(id) {
    onSelectView(id);
    onCloseMobile?.();
  }

  const sidebarContent = (isMobileDrawer = false) => {
    const compact = !isMobileDrawer && collapsed;
    return (
      <div className={`sidebar-inner ${compact ? "is-collapsed" : ""}`}>
        <div className="sidebar-brand">
          <div className="brand-mark" aria-hidden="true">
            <Globe2 size={20} />
          </div>
          {!compact && (
            <div className="brand-text">
              <span className="brand-title">LANDORA AI</span>
              <span className="brand-sub">Global Land Intelligence</span>
            </div>
          )}
          {isMobileDrawer ? (
            <button
              type="button"
              className="icon-btn"
              onClick={onCloseMobile}
              aria-label="Close navigation menu"
            >
              <X size={18} />
            </button>
          ) : (
            <button
              type="button"
              className="icon-btn collapse-btn"
              onClick={onToggleCollapse}
              title={compact ? "Expand sidebar" : "Collapse sidebar"}
              aria-label={compact ? "Expand sidebar" : "Collapse sidebar"}
            >
              {compact ? <PanelLeftOpen size={17} /> : <PanelLeftClose size={17} />}
            </button>
          )}
        </div>

        {!compact && (
          <div className="sidebar-aoi-chip">
            <div className="sidebar-aoi-row">
              <Compass size={14} className="accent-cyan" />
              <span>Confirmed Study Area</span>
            </div>
            <strong>{confirmedAoi ? confirmedAoi.name : "No polygon confirmed"}</strong>
            {confirmedAoi && (
              <small>
                {confirmedAoi.area_km2} km² • EPSG:{confirmedAoi.utm_epsg}
              </small>
            )}
          </div>
        )}

        <nav className="sidebar-nav" aria-label="Workspace Navigation">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const active = activeView === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => handlePick(item.id)}
                className={`nav-item ${active ? "is-active" : ""}`}
                title={compact ? item.label : undefined}
              >
                {active && (
                  <motion.span
                    layoutId={isMobileDrawer ? "nav-pill-mobile" : "nav-pill-desktop"}
                    className="nav-active-bg"
                    transition={{ type: "spring", stiffness: 380, damping: 32 }}
                  />
                )}
                <span className="nav-item-inner">
                  <Icon size={18} className="nav-icon" />
                  {!compact && <span className="nav-label">{item.label}</span>}
                  {!compact && item.badge && (
                    <span className="nav-badge">{item.badge}</span>
                  )}
                </span>
              </button>
            );
          })}
        </nav>

        <div className="sidebar-footer">
          <div className={`engine-status ${health?.status === "ok" ? "ok" : "warn"}`}>
            <span className="status-dot" />
            {!compact && (
              <span>
                GIS Engine: {health?.status === "ok" ? "Connected" : "Checking..."}
              </span>
            )}
          </div>

          <motion.button
            type="button"
            whileTap={{ scale: 0.96 }}
            onClick={onToggleTheme}
            className="theme-switch-btn"
            title={`Switch to ${theme === "dark" ? "Light" : "Dark"} mode`}
          >
            <AnimatePresence mode="wait" initial={false}>
              <motion.span
                key={theme}
                initial={{ rotate: -25, opacity: 0 }}
                animate={{ rotate: 0, opacity: 1 }}
                exit={{ rotate: 25, opacity: 0 }}
                transition={{ duration: 0.16 }}
                className="theme-icon-wrap"
              >
                {theme === "dark" ? <Sun size={16} /> : <Moon size={16} />}
              </motion.span>
            </AnimatePresence>
            {!compact && (
              <span>{theme === "dark" ? "Light Theme" : "Dark Theme"}</span>
            )}
          </motion.button>
        </div>
      </div>
    );
  };

  return (
    <>
      <motion.aside
        className="desktop-sidebar"
        animate={{ width: collapsed ? 76 : 276 }}
        transition={{ duration: 0.24, ease: PAGE_EASE }}
      >
        {sidebarContent(false)}
      </motion.aside>

      <AnimatePresence>
        {mobileOpen && (
          <motion.div
            className="mobile-drawer-backdrop"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.2 }}
            onClick={onCloseMobile}
          >
            <motion.aside
              className="mobile-drawer"
              initial={{ x: -290 }}
              animate={{ x: 0 }}
              exit={{ x: -290 }}
              transition={{ duration: 0.24, ease: PAGE_EASE }}
              onClick={(e) => e.stopPropagation()}
            >
              {sidebarContent(true)}
            </motion.aside>
          </motion.div>
        )}
      </AnimatePresence>
    </>
  );
}
