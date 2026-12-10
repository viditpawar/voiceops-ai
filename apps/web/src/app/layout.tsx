import type { Metadata } from "next";
import { Shell } from "@/components/shell";
import { THEME_INIT_SCRIPT } from "@/components/theme";
import "./globals.css";

export const metadata: Metadata = {
  title: { default: "VoiceOps AI", template: "%s · VoiceOps AI" },
  description:
    "An open-source, cloud-native observability and reliability platform for Voice AI systems, featuring real-time analytics, automated incident management, failure recovery, and infrastructure automation.",
  robots: { index: false, follow: false },
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" suppressHydrationWarning className="h-full antialiased">
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_INIT_SCRIPT }} />
      </head>
      <body className="min-h-full">
        <Shell>{children}</Shell>
      </body>
    </html>
  );
}
