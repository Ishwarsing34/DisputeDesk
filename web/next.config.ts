import type { NextConfig } from "next";

// The browser only ever talks to this site. Requests to /api go to the backend from the server, so
// the session cookie stays first-party and there is no CORS to configure.
const api = process.env.API_ORIGIN ?? "http://127.0.0.1:8020";

const config: NextConfig = {
  compress: false, // compression would hold back the live progress stream
  poweredByHeader: false,
  outputFileTracingRoot: import.meta.dirname,
  turbopack: { root: import.meta.dirname },
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${api}/:path*` }];
  },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Frame-Options", value: "DENY" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "same-origin" },
          { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
        ],
      },
    ];
  },
};

export default config;
