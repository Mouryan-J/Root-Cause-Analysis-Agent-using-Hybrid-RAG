import type { NextConfig } from "next";

// Where the server-side /api proxy sends requests. In Docker this is the API
// container (http://api:8000); it is read when the app is built.
const apiInternalUrl = process.env.API_INTERNAL_URL ?? "http://localhost:8000";

const nextConfig: NextConfig = {
  // A self-contained server in .next/standalone, for the Docker image.
  output: "standalone",
  // Serve the API under /api on the frontend's own port, so the browser needs
  // one origin (and one port forward on the private server), and no CORS.
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${apiInternalUrl}/:path*` }];
  },
};

export default nextConfig;
