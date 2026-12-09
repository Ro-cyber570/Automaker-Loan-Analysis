import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Filing to Funding | Company Financial Monitor",
  description: "Company financial trends, review signals and SEC filing evidence in one workspace.",
  icons: {
    icon: "/favicon.svg",
    shortcut: "/favicon.svg",
  },
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en">
      <body className="antialiased">{children}</body>
    </html>
  );
}
