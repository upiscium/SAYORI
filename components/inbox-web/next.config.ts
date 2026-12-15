import type { NextConfig } from "next";

// ブラウザは inbox-web だけに繋ぐ。/api/* は同一オリジンのまま inbox-api に中継する。
// 中継先は build のときに決まる（compose では既定のサービス名を使う）。
const inboxApiUrl = process.env.INBOX_API_URL ?? "http://inbox-api:8400";

const nextConfig: NextConfig = {
  output: "standalone",
  poweredByHeader: false,
  cacheComponents: true,
  partialPrefetching: true,
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${inboxApiUrl}/api/:path*` }];
  },
};

export default nextConfig;
