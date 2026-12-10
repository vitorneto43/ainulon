import type { Metadata } from "next";
import { Geist, Geist_Mono } from "next/font/google";
import "./globals.css";

const geistSans = Geist({
  variable: "--font-geist-sans",
  subsets: ["latin"],
});

const geistMono = Geist_Mono({
  variable: "--font-geist-mono",
  subsets: ["latin"],
});

export const metadata: Metadata = {
  title: "Ainulon — Busca inteligente com privacidade",
  description:
    "Buscador com respostas de IA, operadores avançados e privacidade por princípio: sem cookies, sem histórico e sem rastreamento.",
  referrer: "no-referrer",
  applicationName: "Ainulon",
  openGraph: {
    title: "Ainulon — Busca inteligente com privacidade",
    description:
      "Busque na web com IA e sem ser rastreado. Sem cookies, sem histórico.",
    url: "https://ainulon.com",
    siteName: "Ainulon",
    locale: "pt_BR",
    type: "website",
  },
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html
      lang="pt-BR"
      className={`${geistSans.variable} ${geistMono.variable} h-full antialiased`}
    >
      <body className="min-h-full flex flex-col">{children}</body>
    </html>
  );
}
