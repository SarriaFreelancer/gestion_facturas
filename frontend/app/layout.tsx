import type { Metadata } from "next";
import "./globals.css";
import SecurityShield from "@/components/SecurityShield";

// La página se genera en cada visita (Cache-Control: no-store) para que, tras una
// actualización, el navegador no siga usando HTML viejo que apunta a archivos que ya no existen.
export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Alimentos Enriko — Control de Facturas & Cotizaciones",
  description: "Gestión documental corporativa con Next.js 16, React 19, FastAPI y MySQL",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="es" className="h-full antialiased">
      <body className="min-h-full flex flex-col">
        {/* <SecurityShield /> deshabilitado temporalmente para permitir copiar texto y menú contextual */}
        {children}
      </body>
    </html>
  );
}
