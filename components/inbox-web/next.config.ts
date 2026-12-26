import type { NextConfig } from "next";

// ブラウザは inbox-web だけに繋ぐ。/api/* は同一オリジンのまま inbox-api に中継する。
// /muse/* は 澪（Muse）の Connector の入口で、同じく中継する（認証は inbox-api が行う）。
// 中継先は build のときに決まる（compose では既定のサービス名を使う）。
const inboxApiUrl = process.env.INBOX_API_URL ?? "http://inbox-api:8400";

const nextConfig: NextConfig = {
  output: "standalone",
  poweredByHeader: false,
  // 開発時の左下の印は出さない（一覧の下のほうの行に重なって、押せなくなる）。
  devIndicators: false,
  cacheComponents: true,
  partialPrefetching: true,
  async rewrites() {
    return [
      { source: "/api/:path*", destination: `${inboxApiUrl}/api/:path*` },
      { source: "/muse/:path*", destination: `${inboxApiUrl}/muse/:path*` },
      // 各ホストからの、返事待ちのセッションの報告（docs/waiting/DESIGN.md）。この 1 つの道だけを中継する。
      { source: "/hosts/report", destination: `${inboxApiUrl}/hosts/report` },
      // 仕事ができるかの確認（サービスの稼働の一覧が見る。ログインは要らない）。
      { source: "/health", destination: `${inboxApiUrl}/health` },
    ];
  },
};

export default nextConfig;
