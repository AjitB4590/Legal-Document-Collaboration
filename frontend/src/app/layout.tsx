import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "VAIDH — Collaborative Legal Workspace",
  description:
    "Strict confidentiality, immutable drafts, and partner-gated merges for multi-client legal matters.",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
