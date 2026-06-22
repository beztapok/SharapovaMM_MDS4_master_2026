import { createBrowserRouter, Navigate } from "react-router-dom";
import { AppShell } from "@/components/layout/AppShell";
import { AboutPage } from "@/pages/About";
import { ChatLogsPage } from "@/pages/ChatLogsPage";
import { ChatPage } from "@/pages/ChatPage";
import { ChatTracePage } from "@/pages/ChatTracePage";
import { ChunksReviewPage } from "@/pages/ChunksReview";
import { CorrectionRulesPage } from "@/pages/CorrectionRules";
import { CurateConflictDetailPage } from "@/pages/CurateConflictDetailPage";
import { CurateConflictsPage } from "@/pages/CurateConflictsPage";
import { CurateTaxonomyPage } from "@/pages/CurateTaxonomyPage";
import { DocumentDetailPage } from "@/pages/DocumentDetail";
import { DocumentsListPage } from "@/pages/DocumentsList";
import { ParseReviewPage } from "@/pages/ParseReview";
import { PushPage } from "@/pages/Push";

export const router = createBrowserRouter([
  {
    path: "/",
    element: <AppShell />,
    children: [
      { index: true, element: <Navigate to="/documents" replace /> },
      { path: "documents", element: <DocumentsListPage /> },
      { path: "documents/:id", element: <DocumentDetailPage /> },
      { path: "documents/:id/parse-review", element: <ParseReviewPage /> },
      { path: "documents/:id/chunks-review", element: <ChunksReviewPage /> },
      { path: "documents/:id/push", element: <PushPage /> },
      { path: "correction-rules", element: <CorrectionRulesPage /> },
      { path: "curate/conflicts", element: <CurateConflictsPage /> },
      { path: "curate/conflicts/:id", element: <CurateConflictDetailPage /> },
      { path: "curate/taxonomy", element: <CurateTaxonomyPage /> },
      { path: "chat", element: <ChatPage /> },
      { path: "chat/logs", element: <ChatLogsPage /> },
      { path: "chat/trace/:traceId", element: <ChatTracePage /> },
      { path: "about", element: <AboutPage /> },
      { path: "*", element: <NotFound /> },
    ],
  },
]);

function NotFound() {
  return (
    <div className="text-center text-slate-500">
      <h1 className="text-2xl font-semibold text-slate-900">404</h1>
      <p>Page not found.</p>
    </div>
  );
}
