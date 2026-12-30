import fs from "node:fs";
import path from "node:path";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const cesiumBaseUrl = "cesium-static";
const cesiumSourceDir = path.resolve(__dirname, "node_modules/cesium/Build/Cesium");
const CESIUM_DIRS = ["Assets", "Workers", "Widgets", "ThirdParty"];

const MIME_TYPES = {
  ".js": "application/javascript; charset=utf-8",
  ".mjs": "application/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".geojson": "application/geo+json; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".svg": "image/svg+xml",
  ".webp": "image/webp",
  ".wasm": "application/wasm",
  ".woff": "font/woff",
  ".woff2": "font/woff2",
  ".xml": "application/xml; charset=utf-8",
  ".glsl": "text/plain; charset=utf-8",
};

function cesiumStaticPlugin() {
  return {
    name: "serve-and-copy-cesium-static",
    configureServer(server) {
      server.middlewares.use(`/${cesiumBaseUrl}`, (req, res, next) => {
        const rawUrl = (req.url || "/").split("?")[0];
        const relPath = decodeURIComponent(rawUrl).replace(/^\/+/, "");
        const resolved = path.resolve(cesiumSourceDir, relPath);
        if (!resolved.startsWith(cesiumSourceDir)) {
          res.statusCode = 403;
          res.end("Forbidden");
          return;
        }
        try {
          if (fs.existsSync(resolved) && fs.statSync(resolved).isFile()) {
            const ext = path.extname(resolved).toLowerCase();
            res.setHeader("Content-Type", MIME_TYPES[ext] || "application/octet-stream");
            fs.createReadStream(resolved).pipe(res);
            return;
          }
        } catch {
          // fall through to 404
        }
        res.statusCode = 404;
        res.end("Cesium static asset not found");
      });
    },
    closeBundle() {
      const distBase = path.resolve(__dirname, "dist", cesiumBaseUrl);
      if (!fs.existsSync(path.resolve(__dirname, "dist"))) return;
      fs.mkdirSync(distBase, { recursive: true });
      for (const dirName of CESIUM_DIRS) {
        const src = path.join(cesiumSourceDir, dirName);
        const dest = path.join(distBase, dirName);
        if (fs.existsSync(src)) {
          fs.cpSync(src, dest, { recursive: true, force: true });
        }
      }
    },
  };
}

export default defineConfig({
  define: {
    CESIUM_BASE_URL: JSON.stringify(`/${cesiumBaseUrl}/`),
  },
  plugins: [react(), cesiumStaticPlugin()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
    },
  },
});
