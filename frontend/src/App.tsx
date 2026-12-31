import { lazy, Suspense, type ReactNode } from "react";
import { Navigate, Route, Routes } from "react-router";
import { useAuth } from "./auth/AuthContext";
import { Shell } from "./components/Shell";
import { EmptyState, ErrorState, Spinner } from "./components/ui";
import { LiveProvider } from "./lib/live";
import { Login } from "./pages/Login";

const Overview = lazy(() => import("./pages/Overview"));
const Events = lazy(() => import("./pages/Events"));
const Detections = lazy(() => import("./pages/Detections"));
const Incidents = lazy(() => import("./pages/Incidents"));
const IncidentDetail = lazy(() => import("./pages/IncidentDetail"));
const Investigations = lazy(() => import("./pages/Investigations"));
const Inventory = lazy(() => import("./pages/Inventory"));
const Reports = lazy(() => import("./pages/Reports"));
const Audit = lazy(() => import("./pages/Audit"));
const Health = lazy(() => import("./pages/Health"));
const Admin = lazy(() => import("./pages/Admin"));

/** Route guard for readability only: the API refuses the data regardless. */
function Guard({ permission, children }: { permission: string[]; children: ReactNode }) {
  const { can } = useAuth();
  if (!can(...permission)) return <EmptyState title="You do not have access to this page">Ask a SOC administrator if you need this role.</EmptyState>;
  return <>{children}</>;
}

export default function App() {
  const { me, loading, error } = useAuth();
  if (loading) return <div className="flex h-full items-center justify-center"><Spinner label="Starting" /></div>;
  if (error) return <div className="flex h-full items-center justify-center"><ErrorState error={error} retry={() => window.location.reload()} /></div>;
  if (!me) return <Login />;
  if (me.permissions.length === 0)
    return <Login notice="Your account is signed in but has no SOC role. Ask a SOC administrator to assign one, then sign in again." />;
  const home = me.permissions.includes("dashboard.read") ? <Overview /> : <Navigate to="/audit" replace />;
  const page = (permission: string[], el: ReactNode) => <Guard permission={permission}>{el}</Guard>;
  return (
    <LiveProvider>
      <Suspense fallback={<Spinner />}>
        <Routes>
          <Route element={<Shell />}>
            <Route index element={<Suspense fallback={<Spinner />}>{home}</Suspense>} />
            <Route path="events" element={page(["event.read"], <Events />)} />
            <Route path="detections" element={page(["detection.read"], <Detections />)} />
            <Route path="incidents" element={page(["incident.read"], <Incidents />)} />
            <Route path="incidents/:id" element={page(["incident.read"], <IncidentDetail />)} />
            <Route path="investigations" element={page(["ai.read"], <Investigations />)} />
            <Route path="inventory" element={page(["inventory.read"], <Inventory />)} />
            <Route path="reports" element={page(["report.read"], <Reports />)} />
            <Route path="audit" element={page(["audit.read"], <Audit />)} />
            <Route path="health" element={page(["dashboard.read"], <Health />)} />
            <Route path="admin" element={page(["admin.users", "admin.config"], <Admin />)} />
            <Route path="*" element={<EmptyState title="Page not found">The address does not match any page.</EmptyState>} />
          </Route>
        </Routes>
      </Suspense>
    </LiveProvider>
  );
}
