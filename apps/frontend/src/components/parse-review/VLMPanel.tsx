import { Bot, Loader2, Sparkles } from "lucide-react";
import {
  useDescribeAllVisuals,
  useDescribePicture,
  useVLMHealth,
  useVLMStatus,
} from "@/api/vlm";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";

interface Props {
  documentId: string;
  onJumpToPage?: (page: number) => void;
}

export function VLMPanel({ documentId, onJumpToPage }: Props) {
  const { data: health } = useVLMHealth();
  const { data: status, isLoading } = useVLMStatus(documentId);
  const describeOne = useDescribePicture(documentId);
  const describeAll = useDescribeAllVisuals(documentId);

  if (!health || health.status === "disabled") {
    // Don't even render the panel — VLM is opt-in.
    return null;
  }

  if (isLoading || !status) return null;

  if (status.total_pictures === 0) return null;

  const remaining = status.pending;
  const allDescribed = remaining === 0;

  return (
    <Card>
      <CardHeader>
        <div className="flex items-start justify-between gap-3">
          <div className="space-y-1">
            <CardTitle className="flex items-center gap-2 text-base">
              <Bot className="h-4 w-4" />
              Figure descriptions
            </CardTitle>
            <CardDescription>
              Generate text descriptions for diagrams / microscopy / charts via
              AWS Bedrock — <span className="font-mono">{status.model_id}</span>.
              The textbook caption stays ground truth; VLM only adds searchable
              context for the knowledge base.
            </CardDescription>
          </div>
          {health.status !== "healthy" && (
            <Badge variant="error" className="shrink-0">
              {health.status === "unavailable" ? "AWS unavailable" : health.status}
            </Badge>
          )}
        </div>
      </CardHeader>

      <CardContent className="space-y-4">
        {/* Counters */}
        <div className="grid grid-cols-3 gap-3 text-sm">
          <div>
            <div className="text-muted-foreground">Total figures</div>
            <div className="text-2xl font-semibold">{status.total_pictures}</div>
          </div>
          <div>
            <div className="text-muted-foreground">Described</div>
            <div className="text-2xl font-semibold text-emerald-600">
              {status.described}
            </div>
          </div>
          <div>
            <div className="text-muted-foreground">Cost</div>
            <div className="text-2xl font-semibold">
              ${status.total_cost_usd.toFixed(4)}
            </div>
          </div>
        </div>

        {/* Batch action */}
        <div className="flex items-center gap-2">
          <Button
            onClick={() => describeAll.mutate()}
            disabled={describeAll.isPending || allDescribed || health.status !== "healthy"}
            size="sm"
          >
            {describeAll.isPending ? (
              <>
                <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                Describing {remaining}…
              </>
            ) : allDescribed ? (
              "All described ✓"
            ) : (
              <>
                <Sparkles className="mr-2 h-4 w-4" />
                Describe {remaining} figures
              </>
            )}
          </Button>
          {describeAll.data && (
            <span className="text-xs text-muted-foreground">
              +{describeAll.data.described} new at ${describeAll.data.total_cost_usd.toFixed(4)}
              {describeAll.data.failed > 0 && (
                <span className="text-destructive"> · {describeAll.data.failed} failed</span>
              )}
            </span>
          )}
        </div>

        {/* Per-picture list (compact) */}
        <div className="space-y-1 text-sm max-h-64 overflow-y-auto rounded-md border p-2">
          {status.pictures.map((p) => (
            <div
              key={p.picture_index}
              className="flex items-center gap-2 py-1 hover:bg-muted/40 px-2 rounded"
            >
              <button
                className="text-xs font-mono text-muted-foreground hover:underline shrink-0 w-24 text-left"
                onClick={() => onJumpToPage?.(p.page_number)}
              >
                pic#{p.picture_index} p{p.page_number}
              </button>
              {p.classification ? (
                <Badge variant="info" className="text-[10px]">
                  {p.classification}
                </Badge>
              ) : (
                <span className="text-xs text-muted-foreground">—</span>
              )}
              {p.has_caption && (
                <span className="text-[10px] text-emerald-600">caption ✓</span>
              )}
              <div className="flex-1" />
              {p.described ? (
                <Badge variant="success" className="text-[10px]">
                  ✓ described
                </Badge>
              ) : (
                <Button
                  size="sm"
                  variant="ghost"
                  className="h-6 px-2 text-xs"
                  disabled={
                    describeOne.isPending && describeOne.variables?.picture_index === p.picture_index
                  }
                  onClick={() => describeOne.mutate({ picture_index: p.picture_index })}
                >
                  {describeOne.isPending && describeOne.variables?.picture_index === p.picture_index ? (
                    <Loader2 className="h-3 w-3 animate-spin" />
                  ) : (
                    "describe"
                  )}
                </Button>
              )}
            </div>
          ))}
        </div>

        {describeAll.isError && (
          <p className="text-xs text-destructive">
            Batch error: {(describeAll.error as Error).message}
          </p>
        )}
      </CardContent>
    </Card>
  );
}
