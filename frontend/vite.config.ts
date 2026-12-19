import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 15001,
    strictPort: true,
    proxy: { "/api": "http://127.0.0.1:15002" },
  },
});
