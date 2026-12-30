import { useEffect } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { AlertCircle, CheckCircle2, Info, Loader2, X } from "lucide-react";

export const PAGE_EASE = [0.22, 1, 0.36, 1];

export function PageTransition({ viewKey, children }) {
  return (
    <AnimatePresence mode="wait">
      <motion.div
        key={viewKey}
        initial={{ opacity: 0, y: 10 }}
        animate={{ opacity: 1, y: 0 }}
        exit={{ opacity: 0, y: -6 }}
        transition={{ duration: 0.22, ease: PAGE_EASE }}
        className="page-stage"
      >
        {children}
      </motion.div>
    </AnimatePresence>
  );
}

export function MotionCard({ children, className = "", delay = 0, hover = true, ...rest }) {
  return (
    <motion.section
      initial={{ opacity: 0, y: 12 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.26, delay, ease: PAGE_EASE }}
      whileHover={hover ? { y: -2, transition: { duration: 0.16 } } : undefined}
      className={`saas-card ${className}`}
      {...rest}
    >
      {children}
    </motion.section>
  );
}

export function MotionButton({
  children,
  className = "",
  variant = "primary",
  size = "md",
  disabled = false,
  onClick,
  type = "button",
  title,
}) {
  return (
    <motion.button
      type={type}
      disabled={disabled}
      onClick={onClick}
      title={title}
      whileTap={disabled ? undefined : { scale: 0.97 }}
      whileHover={disabled ? undefined : { y: -1 }}
      transition={{ duration: 0.12 }}
      className={`btn btn-${variant} btn-${size} ${className}`}
    >
      {children}
    </motion.button>
  );
}

export function AnimatedModal({ open, onClose, title, subtitle, maxWidth = 820, children }) {
  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => {
      if (e.key === "Escape") onClose?.();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  return (
    <AnimatePresence>
      {open && (
        <motion.div
          className="modal-backdrop"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: 0.18 }}
          onClick={onClose}
        >
          <motion.div
            className="modal-panel"
            style={{ maxWidth }}
            initial={{ opacity: 0, scale: 0.96, y: 14 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.97, y: 10 }}
            transition={{ duration: 0.22, ease: PAGE_EASE }}
            onClick={(e) => e.stopPropagation()}
            role="dialog"
            aria-modal="true"
            aria-label={title}
          >
            <div className="modal-head">
              <div>
                <h3>{title}</h3>
                {subtitle && <p className="muted-sm">{subtitle}</p>}
              </div>
              <button
                type="button"
                className="icon-btn"
                onClick={onClose}
                aria-label="Close modal"
              >
                <X size={18} />
              </button>
            </div>
            <div className="modal-body">{children}</div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}

export function SkeletonBlock({ height = 22, width = "100%", className = "" }) {
  return (
    <div
      className={`skeleton-shimmer ${className}`}
      style={{ height, width }}
      aria-hidden="true"
    />
  );
}

export function PredictionSkeleton() {
  return (
    <motion.div
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      className="saas-card"
    >
      <div className="card-head-row">
        <div>
          <SkeletonBlock height={20} width={220} />
          <div style={{ height: 8 }} />
          <SkeletonBlock height={14} width={320} />
        </div>
        <SkeletonBlock height={34} width={140} />
      </div>
      <div className="kpi-grid-4" style={{ marginTop: 16 }}>
        {[0, 1, 2, 3].map((idx) => (
          <div key={idx} className="kpi-tile">
            <SkeletonBlock height={12} width="55%" />
            <div style={{ height: 10 }} />
            <SkeletonBlock height={26} width="72%" />
            <div style={{ height: 8 }} />
            <SkeletonBlock height={12} width="80%" />
          </div>
        ))}
      </div>
      <div style={{ marginTop: 16 }}>
        <SkeletonBlock height={210} width="100%" />
      </div>
    </motion.div>
  );
}

const REAL_JOB_STAGES = [
  { key: "queued", label: "Queued" },
  { key: "downloading_data", label: "Download" },
  { key: "preparing_data", label: "Prepare" },
  { key: "historical_analysis", label: "Historical" },
  { key: "suitability_analysis", label: "Suitability" },
  { key: "simulation", label: "Simulate" },
  { key: "generating_results", label: "Outputs" },
];

export function GisProgressBanner({
  active,
  label = "Running GIS Prediction Workflow",
  activeStep = 1,
  jobStatus = null,
  onCancel,
  onRetry,
}) {
  const showBanner = active || Boolean(jobStatus);
  if (!showBanner) return null;

  const status = jobStatus?.status || (active ? "downloading_data" : "idle");
  const isFailed = status === "failed" || status === "cancelled";
  const isDone = status === "completed";
  const isRunning = !isFailed && !isDone;
  const pct = jobStatus ? Number(jobStatus.progress_pct || 0) : Math.min(95, Math.max(20, (activeStep + 1) * 23));
  const stageIdx = Math.max(0, REAL_JOB_STAGES.findIndex((s) => s.key === status));
  const timings = jobStatus?.timings || {};

  return (
    <AnimatePresence>
      {showBanner && (
        <motion.div
          initial={{ opacity: 0, height: 0 }}
          animate={{ opacity: 1, height: "auto" }}
          exit={{ opacity: 0, height: 0 }}
          transition={{ duration: 0.2 }}
          className={`gis-progress-card ${isFailed ? "gis-progress-error" : ""}`}
        >
          <div className="gis-progress-head">
            <div className="gis-progress-title">
              {isRunning && <Loader2 size={17} className="spin-icon" />}
              {isDone && <CheckCircle2 size={17} style={{ color: "var(--accent-teal)" }} />}
              {isFailed && <AlertCircle size={17} style={{ color: "#f87171" }} />}
              <span>{jobStatus?.message || label}</span>
            </div>
            <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
              {jobStatus?.cache_hit && (
                <span className="pill-tag pill-teal">Cached Hit</span>
              )}
              <span className="pill-tag pill-cyan">
                {pct}%{jobStatus?.elapsed_s ? ` • ${jobStatus.elapsed_s.toFixed(1)}s` : ""}
              </span>
              {isRunning && onCancel && jobStatus?.job_id && (
                <button
                  type="button"
                  className="mini-action-btn"
                  onClick={() => onCancel(jobStatus.job_id)}
                >
                  Cancel
                </button>
              )}
              {isFailed && onRetry && jobStatus?.job_id && (
                <button
                  type="button"
                  className="mini-action-btn mini-action-accent"
                  onClick={() => onRetry(jobStatus.job_id)}
                >
                  Retry Job
                </button>
              )}
            </div>
          </div>

          <div className="progress-track">
            <motion.div
              className="progress-fill"
              initial={{ width: "6%" }}
              animate={{ width: `${Math.max(4, Math.min(100, pct))}%` }}
              transition={{ duration: 0.35, ease: PAGE_EASE }}
            />
          </div>

          <div className="gis-steps-row">
            {REAL_JOB_STAGES.map((st, idx) => {
              const done = isDone || (isRunning && idx <= stageIdx);
              return (
                <span
                  key={st.key}
                  className={`gis-step-chip ${done ? "done" : ""}`}
                >
                  {idx + 1}. {st.label}
                </span>
              );
            })}
          </div>

          {jobStatus?.error && (
            <p className="field-hint-warn" style={{ marginTop: 6, marginBottom: 0 }}>
              {jobStatus.error}
            </p>
          )}
          {Object.keys(timings).length > 0 && (
            <div className="job-timings-row">
              {timings.download_s !== undefined && <span>Data: {timings.download_s}s</span>}
              {timings.prep_s !== undefined && <span>Clip: {timings.prep_s}s</span>}
              {timings.historical_s !== undefined && <span>History: {timings.historical_s}s</span>}
              {timings.suitability_s !== undefined && <span>Suitability: {timings.suitability_s}s</span>}
              {timings.simulation_s !== undefined && <span>Sim: {timings.simulation_s}s</span>}
              {timings.total_s !== undefined && <strong>Total: {timings.total_s}s</strong>}
            </div>
          )}
        </motion.div>
      )}
    </AnimatePresence>
  );
}

export function ToastViewport({ toasts, onDismiss }) {
  return (
    <div className="toast-viewport" aria-live="polite">
      <AnimatePresence>
        {toasts.map((t) => {
          const Icon =
            t.type === "error"
              ? AlertCircle
              : t.type === "success"
              ? CheckCircle2
              : Info;
          return (
            <motion.div
              key={t.id}
              layout
              initial={{ opacity: 0, y: 18, scale: 0.96 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, y: 10, scale: 0.95 }}
              transition={{ duration: 0.2, ease: PAGE_EASE }}
              className={`toast-item toast-${t.type || "info"}`}
            >
              <Icon size={17} className="toast-icon" />
              <div className="toast-copy">
                {t.title && <strong>{t.title}</strong>}
                <span>{t.message}</span>
              </div>
              <button
                type="button"
                className="icon-btn"
                onClick={() => onDismiss(t.id)}
                aria-label="Dismiss notification"
              >
                <X size={14} />
              </button>
            </motion.div>
          );
        })}
      </AnimatePresence>
    </div>
  );
}
