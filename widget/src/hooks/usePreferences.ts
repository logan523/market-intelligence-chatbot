import { useCallback, useEffect, useState } from "react";
import {
  fetchPreferencesWithStatus,
  savePreferences,
  deletePreferences,
  preferencesAreEmpty,
  EMPTY_PREFERENCES,
  Preferences,
} from "../api/preferences";

// Phase 13.5.3 (5/4) — expose the loader status so callers can
// distinguish "user has no prefs" from "API failed". Previously
// callers only saw `isEmpty` which was true in both cases, causing
// the prefs popup to re-fire on every API hiccup.
export type PrefsStatus = "loading" | "loaded" | "empty" | "error";

export function usePreferences() {
  const [preferences, setPreferences] = useState<Preferences>({ ...EMPTY_PREFERENCES });
  const [loaded, setLoaded] = useState(false);
  const [saving, setSaving] = useState(false);
  const [status, setStatus] = useState<PrefsStatus>("loading");
  const [lastError, setLastError] = useState<string | null>(null);

  const load = useCallback(async () => {
    const result = await fetchPreferencesWithStatus();
    setPreferences(result.data);
    setStatus(result.status);
    setLastError(result.status === "error" ? result.error : null);
    setLoaded(true);
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const save = useCallback(async (next: Preferences): Promise<boolean> => {
    setSaving(true);
    try {
      const ok = await savePreferences(next);
      if (ok) {
        setPreferences(next);
        // After save, status should reflect what we just persisted.
        setStatus(preferencesAreEmpty(next) ? "empty" : "loaded");
      }
      return ok;
    } finally {
      setSaving(false);
    }
  }, []);

  const clear = useCallback(async (): Promise<boolean> => {
    const ok = await deletePreferences();
    if (ok) {
      setPreferences({ ...EMPTY_PREFERENCES });
      setStatus("empty");
    }
    return ok;
  }, []);

  const isEmpty = preferencesAreEmpty(preferences);

  return { preferences, loaded, saving, save, clear, isEmpty, status, lastError };
}
