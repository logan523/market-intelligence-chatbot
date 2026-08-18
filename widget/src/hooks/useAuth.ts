import { useMemo } from "react";

interface ChatbotConfig {
  devMode?: boolean;
}

export function useAuth() {
  const isAuthenticated = useMemo(() => {
    // Dev mode: always authenticated
    const config = (window as unknown as Record<string, unknown>).MarketChatbot as ChatbotConfig | undefined;
    if (config?.devMode) return true;

    // Production: check for WordPress logged-in cookie
    return document.cookie.split(";").some((c) => c.trim().startsWith("wordpress_logged_in_"));
  }, []);

  return { isAuthenticated };
}
