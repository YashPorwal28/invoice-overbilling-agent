import "@fontsource/ibm-plex-sans/400.css";
import "@fontsource/ibm-plex-sans/500.css";
import "@fontsource/ibm-plex-sans/600.css";
import "@fontsource/ibm-plex-sans-condensed/600.css";
import "@fontsource/ibm-plex-mono/400.css";
import "./globals.css";
import type { Metadata } from "next";
import Link from "next/link";
import { connection } from "next/server";
import { api } from "@/lib/api";

export const metadata: Metadata = {
  title: { default: "Invoice check", template: "%s - Invoice check" },
  description: "Checks supplier invoices against the contracts they were issued under.",
};

export default async function RootLayout({ children }: LayoutProps<"/">) {
  await connection();
  // Pages report an unreachable service themselves; the header only needs the provider.
  const health = await api.health().catch(() => null);

  return (
    <html lang="en">
      <body className="flex min-h-screen flex-col">
        <a href="#main" className="sr-only focus:not-sr-only focus:p-2">
          Skip to content
        </a>
        <header className="border-b border-ink bg-sheet">
          <div className="mx-auto flex max-w-[1400px] flex-wrap items-baseline gap-x-8 gap-y-1 px-4 py-3">
            <span className="text-lg font-semibold">Invoice check</span>
            <nav className="flex gap-5">
              <Link href="/">Invoices</Link>
              <Link href="/evals">Evaluation results</Link>
            </nav>
          </div>
        </header>
        {health?.provider.id === "scripted" && (
          <p className="border-b border-ink bg-mark px-4 py-1.5 text-sm font-medium">
            <span className="mx-auto block max-w-[1368px]">
              Scripted demo provider: canned rules stand in for the language model.
            </span>
          </p>
        )}
        <main id="main" className="mx-auto w-full max-w-[1400px] flex-1 px-4 py-6">
          {children}
        </main>
        <footer className="border-t border-rule px-4 py-4 text-sm text-soft">
          <p className="mx-auto max-w-[1368px]">
            All suppliers, contracts and invoices here are synthetic. Nothing on this site pays an
            invoice.
          </p>
        </footer>
      </body>
    </html>
  );
}
