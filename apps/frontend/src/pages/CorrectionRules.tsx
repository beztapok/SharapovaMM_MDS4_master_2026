import { ArrowLeft, Loader2, Trash2 } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import {
  useCorrectionRules,
  useCreateRule,
  useDeleteRule,
  useUpdateRule,
} from "@/api/correction-rules";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { DOCLING_LABELS, type DoclingLabel } from "@/types/parse-review";
import type { CorrectionRule } from "@/types/correction-rules";

/**
 * Correction Rules management — list active rules, see how often each fires,
 * pause/resume them, and create new ones from scratch.
 *
 * Rules created automatically via "Save as rule" on a Type Override action
 * also surface here (with source_document_id / source_page_no provenance).
 */
export function CorrectionRulesPage() {
  const { data, isLoading } = useCorrectionRules();
  const [showCreate, setShowCreate] = useState(false);

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <Link
          to="/documents"
          className="inline-flex items-center text-sm text-slate-600 hover:text-slate-900"
        >
          <ArrowLeft className="mr-1 h-4 w-4" /> Back to documents
        </Link>
        <Button size="sm" onClick={() => setShowCreate((v) => !v)}>
          {showCreate ? "Cancel" : "+ New rule"}
        </Button>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Correction rules</CardTitle>
          <CardDescription>
            Reusable matchers re-applied on every document parse. First
            match wins per element. Empty conditions are rejected.
          </CardDescription>
        </CardHeader>
        <CardContent>
          {isLoading && (
            <div className="flex items-center text-slate-500">
              <Loader2 className="mr-2 h-4 w-4 animate-spin" /> Loading…
            </div>
          )}
          {data && (
            <div className="space-y-1 text-sm">
              <div className="mb-2 text-slate-600">
                {data.active} active / {data.total} total
              </div>
              {data.rules.length === 0 && (
                <div className="text-slate-500 italic">
                  No rules yet — create one above or via "Save as rule" on a
                  type override.
                </div>
              )}
              {data.rules.map((rule) => (
                <RuleRow key={rule.id} rule={rule} />
              ))}
            </div>
          )}
        </CardContent>
      </Card>

      {showCreate && <CreateRuleForm onDone={() => setShowCreate(false)} />}
    </div>
  );
}

function RuleRow({ rule }: { rule: CorrectionRule }) {
  const update = useUpdateRule(rule.id);
  const del = useDeleteRule();

  return (
    <div className="rounded-md border border-slate-200 p-3 hover:bg-slate-50">
      <div className="flex items-start justify-between gap-3">
        <div className="flex-1">
          <div className="font-medium">{rule.description}</div>
          <div className="mt-1 flex flex-wrap gap-1 font-mono text-[11px]">
            <Badge variant="info">
              IF {ruleConditionText(rule.condition)}
            </Badge>
            <Badge variant="success">
              THEN {ruleActionText(rule.action)}
            </Badge>
            {rule.times_applied > 0 && (
              <Badge variant="neutral">applied {rule.times_applied}×</Badge>
            )}
            {!rule.is_active && <Badge variant="warning">paused</Badge>}
          </div>
          {rule.source_document_id && (
            <div className="mt-1 text-[10px] text-slate-400">
              from doc {rule.source_document_id.slice(0, 8)} p{rule.source_page_no}
            </div>
          )}
        </div>
        <div className="flex flex-col gap-1">
          <Button
            size="sm"
            variant={rule.is_active ? "ghost" : "secondary"}
            onClick={() => update.mutate({ is_active: !rule.is_active })}
            disabled={update.isPending}
          >
            {rule.is_active ? "Pause" : "Resume"}
          </Button>
          <Button
            size="sm"
            variant="danger"
            onClick={() => {
              if (confirm(`Delete rule "${rule.description}"?`)) {
                del.mutate(rule.id);
              }
            }}
            disabled={del.isPending}
          >
            <Trash2 className="h-3 w-3" />
          </Button>
        </div>
      </div>
    </div>
  );
}

function CreateRuleForm({ onDone }: { onDone: () => void }) {
  const create = useCreateRule();
  const [description, setDescription] = useState("");
  const [condLabel, setCondLabel] = useState<DoclingLabel | "">("");
  const [textStartsWith, setTextStartsWith] = useState("");
  const [textRegex, setTextRegex] = useState("");
  const [actionLabel, setActionLabel] = useState<DoclingLabel | "">("");
  const [actionRole, setActionRole] = useState("");

  const canSubmit =
    description.trim().length >= 3 &&
    (condLabel || textStartsWith || textRegex) &&
    (actionLabel || actionRole);

  const submit = () => {
    create.mutate(
      {
        description: description.trim(),
        condition: {
          docling_label: condLabel || null,
          text_starts_with: textStartsWith || null,
          text_matches: textRegex || null,
        },
        action: {
          set_label: (actionLabel || null) as DoclingLabel | null,
          set_content_role: actionRole || null,
        },
      },
      {
        onSuccess: () => {
          onDone();
        },
      },
    );
  };

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">New correction rule</CardTitle>
        <CardDescription>
          At least one condition AND at least one action are required.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        <div>
          <label className="text-xs text-slate-600">Description</label>
          <Input
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="e.g. WSAVA copyright footers → header_footer"
          />
        </div>

        <div className="rounded-md border border-slate-200 p-3">
          <div className="mb-2 text-xs font-medium text-slate-700">
            Condition (ANDed)
          </div>
          <div className="grid grid-cols-2 gap-2">
            <select
              value={condLabel}
              onChange={(e) => setCondLabel(e.target.value as DoclingLabel)}
              className="rounded border border-slate-300 px-2 py-1 text-xs"
            >
              <option value="">(any label)</option>
              {DOCLING_LABELS.map((l) => (
                <option key={l} value={l}>{l}</option>
              ))}
            </select>
            <Input
              value={textStartsWith}
              onChange={(e) => setTextStartsWith(e.target.value)}
              placeholder="text starts with…"
            />
            <Input
              value={textRegex}
              onChange={(e) => setTextRegex(e.target.value)}
              placeholder="regex (re.IGNORECASE)"
              className="col-span-2"
            />
          </div>
        </div>

        <div className="rounded-md border border-slate-200 p-3">
          <div className="mb-2 text-xs font-medium text-slate-700">Action</div>
          <div className="grid grid-cols-2 gap-2">
            <select
              value={actionLabel}
              onChange={(e) => setActionLabel(e.target.value as DoclingLabel)}
              className="rounded border border-slate-300 px-2 py-1 text-xs"
            >
              <option value="">(don't change label)</option>
              {DOCLING_LABELS.map((l) => (
                <option key={l} value={l}>set_label = {l}</option>
              ))}
            </select>
            <Input
              value={actionRole}
              onChange={(e) => setActionRole(e.target.value)}
              placeholder="set_content_role (optional)"
            />
          </div>
        </div>

        {create.isError && (
          <div className="text-red-600 text-xs">
            {(create.error as Error).message}
          </div>
        )}

        <div className="flex justify-end gap-2">
          <Button variant="ghost" size="sm" onClick={onDone}>
            Cancel
          </Button>
          <Button
            size="sm"
            disabled={!canSubmit || create.isPending}
            onClick={submit}
          >
            {create.isPending ? (
              <Loader2 className="h-3 w-3 animate-spin" />
            ) : (
              "Create rule"
            )}
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

function ruleConditionText(c: CorrectionRule["condition"]): string {
  const parts: string[] = [];
  if (c.docling_label) parts.push(`label=${c.docling_label}`);
  if (c.text_starts_with) parts.push(`starts="${c.text_starts_with}"`);
  if (c.text_matches) parts.push(`matches=/${c.text_matches}/i`);
  if (c.page_position) parts.push(`pos=${c.page_position}`);
  return parts.join(" AND ") || "(empty)";
}

function ruleActionText(a: CorrectionRule["action"]): string {
  const parts: string[] = [];
  if (a.set_label) parts.push(`label=${a.set_label}`);
  if (a.set_include_in_chunks !== undefined && a.set_include_in_chunks !== null)
    parts.push(`include=${a.set_include_in_chunks}`);
  if (a.set_content_role) parts.push(`role=${a.set_content_role}`);
  return parts.join(", ") || "(empty)";
}
