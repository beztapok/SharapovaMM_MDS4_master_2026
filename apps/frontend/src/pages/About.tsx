import { useQuery } from "@tanstack/react-query";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { apiClient } from "@/api/client";

interface HealthResponse {
  status: string;
  db?: string;
  redis?: string;
  chroma?: string;
}

export function AboutPage() {
  const { data, isLoading, error } = useQuery<HealthResponse>({
    queryKey: ["health"],
    queryFn: async () => (await apiClient.get<HealthResponse>("/health")).data,
    refetchInterval: 5000,
  });

  return (
    <div className="space-y-6">
      <h1 className="text-2xl font-semibold">About</h1>

      <Card>
        <CardHeader>
          <CardTitle>VetDoc QA Pipeline — Phase 1</CardTitle>
        </CardHeader>
        <CardContent className="space-y-2 text-sm text-slate-700">
          <p>
            Local QA pipeline for veterinary PDFs before ingest into a RAG knowledge base.
            Workflow: upload → parse + auto-QA → manual review → approve gate → chunk →
            enrich metadata → validate → push to ChromaDB.
          </p>
          <p>
            Phase 2 (Agentic RAG with Self-Reflection) and Phase 3 (GraphRAG + RAGAS
            evaluation) build on top of the chunks produced here. The data shape is
            future-proofed so neither phase requires re-indexing the corpus.
          </p>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Backend health</CardTitle>
        </CardHeader>
        <CardContent>
          {isLoading && <div className="text-slate-500">Checking…</div>}
          {error && (
            <div className="text-red-600">
              Backend unreachable: {(error as Error).message}
            </div>
          )}
          {data && (
            <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <Item label="status" value={data.status} />
              <Item label="db" value={data.db} />
              <Item label="redis" value={data.redis} />
              <Item label="chroma" value={data.chroma} />
            </dl>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

function Item({ label, value }: { label: string; value?: string }) {
  const tone = value === "ok" ? "success" : value ? "error" : "default";
  return (
    <div className="rounded-md border border-slate-200 p-3">
      <dt className="text-xs uppercase tracking-wide text-slate-500">{label}</dt>
      <dd className="mt-1">
        <Badge variant={tone}>{value ?? "—"}</Badge>
      </dd>
    </div>
  );
}
