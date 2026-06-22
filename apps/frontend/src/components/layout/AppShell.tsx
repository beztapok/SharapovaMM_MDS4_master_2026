import { Bell, FlaskConical, Tag } from "lucide-react";
import { NavLink, Outlet, useLocation } from "react-router-dom";
import { usePendingConflictsCount } from "@/api/conflicts";
import { usePendingTaxonomyCount } from "@/api/taxonomy";
import { ToastProvider } from "@/components/ui/toast";
import { useDocumentTransitionToasts } from "@/hooks/useDocumentTransitionToasts";
import { cn } from "@/lib/utils";

const navItems = [
  { to: "/documents", label: "Documents" },
  { to: "/correction-rules", label: "Rules" },
  { to: "/chat", label: "Chat" },
  { to: "/about", label: "About" },
];

export function AppShell() {
  // Parse-review is a side-by-side reading tool; let it use the full viewport
  // width on wide monitors instead of being squeezed into the default 1280px.
  const { pathname } = useLocation();
  const wide = pathname.includes("/parse-review") || pathname === "/chat";
  const mainWidth = wide ? "max-w-[1800px]" : "max-w-7xl";

  return (
    // ToastProvider wraps the whole shell so toasts persist across page
    // navigation. ``DocumentTransitionWatcher`` lives inside it so the
    // notifications hook can call ``useToast`` and ``useNavigate``.
    <ToastProvider>
      <div className="min-h-screen bg-slate-50 text-slate-900">
        <header className="sticky top-0 z-10 border-b border-slate-200 bg-white">
          <div className="mx-auto flex h-14 max-w-7xl items-center gap-6 px-6">
            <NavLink to="/" className="flex items-center gap-2 font-semibold">
              <FlaskConical className="h-5 w-5 text-emerald-600" />
              <span>VetDoc QA</span>
            </NavLink>
            <nav className="flex items-center gap-1">
              {navItems.map((item) => (
                <NavLink
                  key={item.to}
                  to={item.to}
                  className={({ isActive }) =>
                    cn(
                      "rounded-md px-3 py-1.5 text-sm transition-colors",
                      isActive
                        ? "bg-slate-100 text-slate-900"
                        : "text-slate-600 hover:bg-slate-50 hover:text-slate-900",
                    )
                  }
                >
                  {item.label}
                </NavLink>
              ))}
              <ConflictsBadge />
              <TaxonomyBadge />
            </nav>
          </div>
        </header>
        <main className={cn("mx-auto px-6 py-8", mainWidth)}>
          <Outlet />
        </main>
        <DocumentTransitionWatcher />
      </div>
    </ToastProvider>
  );
}

/** Headless component that polls documents and emits toast notifications
 * on transitions (FR-UX19). Renders nothing — pure side-effect hook host. */
function DocumentTransitionWatcher() {
  useDocumentTransitionToasts();
  return null;
}

function TaxonomyBadge() {
  // Polls /api/agent/taxonomy-suggestions?status=pending&limit=1 every 60s.
  const { data: count = 0 } = usePendingTaxonomyCount();
  if (count === 0) {
    return null;
  }
  return (
    <NavLink
      to="/curate/taxonomy"
      data-testid="appshell-taxonomy-badge"
      className={({ isActive }) =>
        cn(
          "ml-1 inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs font-medium transition-colors",
          isActive
            ? "bg-indigo-100 text-indigo-800"
            : "bg-indigo-50 text-indigo-700 hover:bg-indigo-100",
        )
      }
      title={`${count} pending taxonomy clusters`}
    >
      <Tag className="h-3 w-3" />
      {count}
    </NavLink>
  );
}

function ConflictsBadge() {
  // Polls /api/agent/conflicts?status=pending&limit=1 every 60s — surfaces
  // the curator queue without spamming the API on every page change.
  const { data: count = 0 } = usePendingConflictsCount();
  if (count === 0) {
    return null;
  }
  return (
    <NavLink
      to="/curate/conflicts"
      data-testid="appshell-conflicts-badge"
      className={({ isActive }) =>
        cn(
          "ml-1 inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs font-medium transition-colors",
          isActive
            ? "bg-amber-100 text-amber-800"
            : "bg-amber-50 text-amber-700 hover:bg-amber-100",
        )
      }
      title={`${count} pending conflicts`}
    >
      <Bell className="h-3 w-3" />
      {count}
    </NavLink>
  );
}
