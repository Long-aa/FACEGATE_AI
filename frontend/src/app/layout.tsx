import type { Metadata } from "next";
import "./globals.css";
import { ToastContainer } from "@/components/ui/ToastNotification";
import { ConfirmDialogContainer } from "@/components/ui/ConfirmDialog";
import { TFLiteConsoleFilter } from "@/components/TFLiteConsoleFilter";
import { AuthGuard } from "@/components/auth/AuthGuard";

export const metadata: Metadata = {
  title: "FaceGate AI — Hệ Thống Kiểm Soát An Toàn",
  description: "Hệ thống kiểm soát ra vào thông minh sử dụng AI nhận diện khuôn mặt",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="vi" suppressHydrationWarning>
      <head>
        <link rel="preconnect" href="https://fonts.googleapis.com" />
        <link rel="preconnect" href="https://fonts.gstatic.com" crossOrigin="anonymous" />
        <link
          href="https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700;800;900&display=swap"
          rel="stylesheet"
        />
        <script
          dangerouslySetInnerHTML={{
            __html: `(function(){try{var t=localStorage.getItem('facegate_theme');if(t==='light'){document.documentElement.classList.add('light');}}catch(e){}})();`,
          }}
        />
      </head>
      <body>
        <TFLiteConsoleFilter />
        <AuthGuard>{children}</AuthGuard>
        <ToastContainer />
        <ConfirmDialogContainer />
      </body>
    </html>
  );
}
