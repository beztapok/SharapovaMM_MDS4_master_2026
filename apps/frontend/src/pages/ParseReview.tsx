import { ArrowLeft, Loader2 } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { useParseReport, usePages } from "@/api/parse-review";
import { useDocument } from "@/api/documents";
import { Card, CardContent } from "@/components/ui/card";
import { ContentClassificationCard } from "@/components/parse-review/ContentClassificationCard";
import { PageDiffViewer } from "@/components/parse-review/PageDiffViewer";
import { PageNavigator } from "@/components/parse-review/PageNavigator";
import { ParseReportSummary } from "@/components/parse-review/ParseReportSummary";
import { RegionHintsPanel } from "@/components/parse-review/RegionHintsPanel";
import { VLMPanel } from "@/components/parse-review/VLMPanel";
import { StatusPill } from "@/components/ui/status-pill";

export function ParseReviewPage() {
  const { id } = useParams<{ id: string }>();
  const [searchParams, setSearchParams] = useSearchParams();
  const { data: doc } = useDocument(id, { pollMs: 5000 });
  const { data: pagesData, isLoading } = usePages(id);

  const { data: report } = useParseReport(id);
  const pageParam = parseInt(searchParams.get("page") ?? "1", 10);
  const [currentPage, setCurrentPage] = useState<number>(
    Number.isFinite(pageParam) && pageParam > 0 ? pageParam : 1,
  );

  useEffect(() => {
    setSearchParams(
      (prev) => {
        const sp = new URLSearchParams(prev);
        sp.set("page", String(currentPage));
        return sp;
      },
      { replace: true },
    );
  }, [currentPage, setSearchParams]);

  const pages = pagesData?.pages ?? [];
  const activePage =
    pages.find((p) => p.page_number === currentPage) ?? pages[0];

  // If parsing isn't done yet, show a friendly waiting state.
  const parsingNotReady =
    doc &&
    ["pending", "parsing"].includes(doc.status) &&
    pages.length === 0;

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <Link
          to={`/documents/${id}`}
          className="inline-flex items-center gap-1 text-sm text-slate-600 hover:text-slate-900"
        >
          <ArrowLeft className="h-4 w-4" /> Back to document
        </Link>
        {doc && (
          <div className="flex items-center gap-2 text-sm text-slate-600">
            <span className="font-medium text-slate-900">{doc.title}</span>
            <span>·</span>
            <span>{doc.language.toUpperCase()}</span>
            <StatusPill status={doc.status} />
          </div>
        )}
      </div>

      <h1 className="text-2xl font-semibold">Parse Review</h1>

      {parsingNotReady ? (
        <Card>
          <CardContent className="flex h-64 flex-col items-center justify-center gap-3 text-slate-500">
            <Loader2 className="h-8 w-8 animate-spin" />
            <div>Parsing in progress…</div>
            <div className="text-xs">
              The Docling worker is processing this PDF. Page entries will appear here as they're produced.
            </div>
          </CardContent>
        </Card>
      ) : isLoading ? (
        <div className="text-slate-500">Loading pages…</div>
      ) : pages.length === 0 ? (
        <Card>
          <CardContent className="flex h-48 items-center justify-center text-slate-500">
            No pages found for this document yet.
          </CardContent>
        </Card>
      ) : (
        <>
          <PageNavigator
            pages={pages}
            currentPage={activePage?.page_number ?? 1}
            onChange={(n) => setCurrentPage(n)}
            documentId={id ?? ""}
            activePage={activePage}
          />

          {activePage && id && (
            <PageDiffViewer
              documentId={id}
              pageNumber={activePage.page_number}
            />
          )}

          {id && (
            <ContentClassificationCard
              classification={report?.checks?.content_classification as any}
            />
          )}

          {id && activePage && (
            <RegionHintsPanel documentId={id} pageNumber={activePage.page_number} />
          )}

          {id && (
            <VLMPanel
              documentId={id}
              onJumpToPage={(n) => setCurrentPage(n)}
            />
          )}

          {id && (
            <ParseReportSummary
              documentId={id}
              onJumpToPage={(n) => setCurrentPage(n)}
            />
          )}
        </>
      )}
    </div>
  );
}
