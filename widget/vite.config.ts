import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  build: {
    lib: {
      entry: "src/main.tsx",
      name: "MarketChatbot",
      formats: ["iife"],
      fileName: () => "market-intelligence-chatbot.iife.js",
    },
    rollupOptions: {
      // Bundle everything — no externals for IIFE
    },
    cssCodeSplit: false, // Inline CSS into the JS bundle
  },
  define: {
    "process.env.NODE_ENV": JSON.stringify("production"),
  },
});
