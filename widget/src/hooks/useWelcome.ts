import { useEffect, useState } from "react";
import { fetchWelcome, type WelcomePayload } from "../api/welcome";

export interface UseWelcomeReturn {
  payload: WelcomePayload | null;
  status: "idle" | "loading" | "ready" | "error";
}

/**
 * Phase 5C, PR-B: fetch the welcome payload on widget mount.
 *
 * Fires exactly ONCE per component mount. Cancels gracefully if the
 * component unmounts before the fetch resolves (no setState-after-unmount
 * warnings). Handles first-time users (no UserActivity row yet) — the
 * backend returns a generic payload rather than an error.
 */
export function useWelcome(): UseWelcomeReturn {
  const [payload, setPayload] = useState<WelcomePayload | null>(null);
  const [status, setStatus] = useState<"idle" | "loading" | "ready" | "error">("idle");

  useEffect(() => {
    let cancelled = false;
    setStatus("loading");
    (async () => {
      const result = await fetchWelcome();
      if (cancelled) return;
      if (result) {
        setPayload(result);
        setStatus("ready");
      } else {
        setStatus("error");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  return { payload, status };
}
