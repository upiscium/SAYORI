import type { Metadata, Viewport } from "next";
import Script from "next/script";
import "./globals.css";

export const metadata: Metadata = {
  title: "SAYORI",
  description: "受信箱",
  robots: { index: false, follow: false },
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  colorScheme: "dark",
  themeColor: "#060405",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="ja">
      <body>
        {children}
        {/* 背景の夜空。body の先頭に自分で入るので、画面の組み立ての後に読み込む。 */}
        <Script src="/sky.js" />
      </body>
    </html>
  );
}
