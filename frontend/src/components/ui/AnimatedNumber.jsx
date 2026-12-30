import { useEffect, useRef, useState } from "react";
import { useReducedMotion } from "framer-motion";

export default function AnimatedNumber({
  value,
  decimals = 2,
  duration = 550,
  prefix = "",
  suffix = "",
}) {
  const shouldReduceMotion = useReducedMotion();
  const target = Number(value);
  const isValid = Number.isFinite(target);

  const [display, setDisplay] = useState(() => (isValid ? target : 0));
  const prevRef = useRef(isValid ? target : 0);

  useEffect(() => {
    if (!isValid) return;
    if (shouldReduceMotion) {
      prevRef.current = target;
      setDisplay(target);
      return;
    }

    const startVal = prevRef.current;
    const delta = target - startVal;
    if (Math.abs(delta) < 1e-6) {
      setDisplay(target);
      return;
    }

    let rafId = null;
    const startTime = performance.now();

    const tick = (now) => {
      const elapsed = now - startTime;
      const t = Math.min(1, elapsed / duration);
      // Fast ease-out cubic
      const eased = 1 - Math.pow(1 - t, 3);
      const current = startVal + delta * eased;
      setDisplay(current);
      if (t < 1) {
        rafId = requestAnimationFrame(tick);
      } else {
        prevRef.current = target;
        setDisplay(target);
      }
    };

    rafId = requestAnimationFrame(tick);
    return () => {
      if (rafId !== null) cancelAnimationFrame(rafId);
      prevRef.current = target;
    };
  }, [target, isValid, duration, shouldReduceMotion]);

  if (!isValid) return <span>—</span>;

  const formatted = Number(display).toLocaleString(undefined, {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });

  return (
    <span className="tabular-nums">
      {prefix}
      {formatted}
      {suffix}
    </span>
  );
}
