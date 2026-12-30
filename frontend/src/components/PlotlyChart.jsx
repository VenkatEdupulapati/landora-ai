import { useEffect, useRef } from "react";
import { motion } from "framer-motion";
import { Download } from "lucide-react";
import Plotly from "plotly.js-dist-min";
import { PAGE_EASE } from "./ui/MotionPrimitives.jsx";

export default function PlotlyChart({
  data,
  layout,
  height = 310,
  theme = "dark",
  showDownloadPng = false,
  exportFilename = "landora-ai-gis-chart",
}) {
  const elRef = useRef(null);

  function handleDownloadPng() {
    if (!elRef.current) return;
    Promise.resolve(
      Plotly.downloadImage(elRef.current, {
        format: "png",
        width: 1200,
        height: Math.max(600, height * 2),
        filename: exportFilename,
      })
    ).catch(() => {});
  }

  useEffect(() => {
    const node = elRef.current;
    if (!node) return;
    const isDark = theme === "dark";
    const textColor = isDark ? "#cbd5e1" : "#1e293b";
    const gridColor = isDark ? "rgba(148, 163, 184, 0.14)" : "rgba(15, 23, 42, 0.08)";
    const plotBg = isDark ? "rgba(15, 23, 42, 0.45)" : "#f8fafc";

    const mergedLayout = {
      margin: { t: 44, r: 18, b: 54, l: 56 },
      paper_bgcolor: "rgba(0,0,0,0)",
      plot_bgcolor: plotBg,
      font: {
        family: "Inter, Segoe UI, system-ui, sans-serif",
        size: 12,
        color: textColor,
      },
      hoverlabel: {
        bgcolor: isDark ? "#0f172a" : "#ffffff",
        bordercolor: isDark ? "#22d3ee" : "#0284c7",
        font: { color: isDark ? "#f8fafc" : "#0f172a" },
      },
      ...layout,
      xaxis: {
        gridcolor: gridColor,
        zerolinecolor: gridColor,
        tickfont: { color: textColor },
        ...(layout?.xaxis || {}),
      },
      yaxis: {
        gridcolor: gridColor,
        zerolinecolor: gridColor,
        tickfont: { color: textColor },
        ...(layout?.yaxis || {}),
      },
    };

    Plotly.react(node, data, mergedLayout, { responsive: true, displayModeBar: false });
  }, [data, layout, theme]);

  useEffect(() => {
    const node = elRef.current;
    if (!node) return;
    const observer = new ResizeObserver(() => {
      if (
        !node.isConnected ||
        node.offsetParent === null ||
        node.clientWidth <= 0 ||
        node.clientHeight <= 0
      ) {
        return;
      }
      Promise.resolve(Plotly.Plots.resize(node)).catch(() => {});
    });
    observer.observe(node);
    return () => {
      observer.disconnect();
      Plotly.purge(node);
    };
  }, []);

  return (
    <motion.div
      initial={{ opacity: 0, y: 8 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.28, ease: PAGE_EASE }}
      className="plotly-host"
      style={{ position: "relative", width: "100%", height: `${height}px` }}
    >
      {showDownloadPng && (
        <button
          type="button"
          className="chart-png-btn"
          onClick={handleDownloadPng}
          title="Download high-resolution PNG chart"
        >
          <Download size={13} />
          <span>PNG</span>
        </button>
      )}
      <div ref={elRef} style={{ width: "100%", height: "100%" }} />
    </motion.div>
  );
}
