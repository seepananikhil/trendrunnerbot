import { lazy, Suspense } from "react"
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom"
import { ThemeProvider } from "next-themes"
import { Toaster } from "@/components/ui/sonner"
import { TooltipProvider } from "@/components/ui/tooltip"
import { Layout } from "@/components/layout"
import { StatusProvider } from "@/lib/status"
import { AuthProvider, AuthGate } from "@/lib/auth"
import { ManualTradingPage } from "@/pages/manual"

const LogsPage = lazy(() => import("@/pages/logs"))
const LivePage = lazy(() => import("@/pages/live").then(m => ({ default: m.LivePage })))
const PaperPage = lazy(() => import("@/pages/paper").then(m => ({ default: m.PaperPage })))
const SettingsPage = lazy(() => import("@/pages/settings").then(m => ({ default: m.SettingsPage })))
const PlaygroundPage = lazy(() => import("@/pages/playground").then(m => ({ default: m.PlaygroundPage })))
const SwingPage = lazy(() => import("@/pages/swing").then(m => ({ default: m.SwingPage })))
const OrderFlowPage = lazy(() => import("@/pages/orderflow").then(m => ({ default: m.OrderFlowPage })))
const LoginPage = lazy(() => import("@/pages/login").then(m => ({ default: m.LoginPage })))

function PageFallback() {
  return (
    <div className="flex h-full w-full items-center justify-center min-h-[260px] text-xs font-mono text-muted-foreground animate-pulse">
      Loading...
    </div>
  )
}

export function App() {
  return (
    <ThemeProvider attribute="class" defaultTheme="dark" enableSystem>
      <TooltipProvider delay={300}>
        <AuthProvider>
          <BrowserRouter>
            <StatusProvider>
              <Routes>
                <Route path="/login" element={<Suspense fallback={<PageFallback />}><LoginPage /></Suspense>} />
                <Route
                  path="/*"
                  element={
                    <AuthGate>
                      <Layout>
                        <Suspense fallback={<PageFallback />}>
                          <Routes>
                            <Route path="/" element={<Navigate to="/live" replace />} />
                            <Route path="/logs" element={<LogsPage />} />
                            <Route path="/live" element={<LivePage />} />
                            <Route path="/scalp" element={<ManualTradingPage />} />
                            <Route path="/performance" element={<PaperPage />} />
                            <Route path="/swing" element={<SwingPage />} />
                            <Route path="/orderflow" element={<OrderFlowPage />} />
                            <Route path="/paper" element={<Navigate to="/performance" replace />} />
                            <Route path="/settings" element={<SettingsPage />} />
                            <Route path="/playground" element={<PlaygroundPage />} />
                            <Route path="*" element={<Navigate to="/live" replace />} />
                          </Routes>
                        </Suspense>
                      </Layout>
                    </AuthGate>
                  }
                />
              </Routes>
            </StatusProvider>
            <Toaster position="bottom-right" richColors closeButton />
          </BrowserRouter>
        </AuthProvider>
      </TooltipProvider>
    </ThemeProvider>
  )
}

export default App
