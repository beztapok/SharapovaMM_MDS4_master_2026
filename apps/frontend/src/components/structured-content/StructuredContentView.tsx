import { GitBranch, ListOrdered, Grid3X3, Pill, Stethoscope, Activity, Recycle, Globe } from "lucide-react";
import type { ReactNode } from "react";
import { Badge } from "@/components/ui/badge";
import type { StructuredContentKind } from "@/types/chunk";

interface Props {
  kind: StructuredContentKind;
  data: Record<string, unknown>;
}

/**
 * Router component — picks the right kind-specific view. Used on the
 * chunks-review page when a master chunk is expanded so the curator can
 * see the structure their VLM extracted (or edit it via the JSON dialog).
 *
 * Children chunks don't render the master structure; they show their own
 * atomic text in the main chunk-table cell.
 */
export function StructuredContentView({ kind, data }: Props) {
  // VLM has already produced JSON validated against the kind-specific schema
  // server-side (parse_structured_content); double-cast through `unknown` is
  // intentional — the structural guarantee is enforced by the discriminated
  // union upstream.
  switch (kind) {
    case "decision_tree":
      return <DecisionTreeView data={data as unknown as DecisionTreeData} />;
    case "procedure":
      return <ProcedureView data={data as unknown as ProcedureData} />;
    case "matrix":
      return <MatrixView data={data as unknown as MatrixData} />;
    case "conditional_dosing":
      return <DosingView data={data as unknown as DosingData} />;
    case "differential":
      return <DifferentialView data={data as unknown as DifferentialData} />;
    case "correlation":
      return <CorrelationView data={data as unknown as CorrelationData} />;
    case "life_cycle":
      return <LifeCycleView data={data as unknown as LifeCycleData} />;
    case "geographic_distribution":
      return <GeographicDistributionView data={data as unknown as GeoDistData} />;
  }
}

// ───────────────────── shared layout ─────────────────────

interface SectionProps {
  icon: ReactNode;
  title: string;
  topic?: string;
  children: ReactNode;
}

function Section({ icon, title, topic, children }: SectionProps) {
  return (
    <div className="rounded-md border border-indigo-200 bg-indigo-50/40 p-3 text-sm">
      <div className="mb-2 flex items-center gap-2 text-indigo-900">
        <span className="text-indigo-600">{icon}</span>
        <span className="font-semibold">{title}</span>
        {topic && (
          <Badge variant="info" className="ml-1">
            {topic}
          </Badge>
        )}
      </div>
      {children}
    </div>
  );
}

// ───────────────────── decision_tree ─────────────────────

interface DTNode {
  id: number;
  question: string;
  yes: number | string;
  no: number | string;
}
interface DTOutcome {
  id: string;
  label: string;
  summary: string;
}
interface DecisionTreeData {
  topic: string;
  root_node_id: number;
  nodes: DTNode[];
  outcomes: DTOutcome[];
}

function DecisionTreeView({ data }: { data: DecisionTreeData }) {
  return (
    <Section icon={<GitBranch className="h-4 w-4" />} title="Decision tree" topic={data.topic}>
      <div className="space-y-3">
        <div>
          <div className="mb-1 text-xs font-medium uppercase tracking-wide text-slate-500">
            Nodes
          </div>
          <ul className="space-y-1">
            {data.nodes.map((n) => (
              <li key={n.id} className="font-mono text-xs">
                <span className="text-slate-500">#{n.id}</span>{" "}
                <span className="text-slate-900">{n.question}</span>
                <span className="ml-2 text-emerald-700">→ YES: {String(n.yes)}</span>
                <span className="ml-2 text-rose-700">→ NO: {String(n.no)}</span>
              </li>
            ))}
          </ul>
        </div>
        <div>
          <div className="mb-1 text-xs font-medium uppercase tracking-wide text-slate-500">
            Outcomes
          </div>
          <ul className="space-y-1">
            {data.outcomes.map((o) => (
              <li key={o.id} className="text-sm">
                <Badge variant="success" className="mr-2 font-mono">
                  {o.id}
                </Badge>
                <span className="font-medium">{o.label}:</span>{" "}
                <span className="text-slate-700">{o.summary}</span>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </Section>
  );
}

// ───────────────────── procedure ─────────────────────

interface ProcedureStep {
  index: number;
  action: string;
  duration?: string | null;
  notes?: string | null;
}
interface ProcedureData {
  topic: string;
  preconditions?: string[];
  steps: ProcedureStep[];
  termination_criteria?: string[];
}

function ProcedureView({ data }: { data: ProcedureData }) {
  return (
    <Section icon={<ListOrdered className="h-4 w-4" />} title="Procedure" topic={data.topic}>
      {data.preconditions && data.preconditions.length > 0 && (
        <div className="mb-2">
          <div className="text-xs font-medium uppercase tracking-wide text-slate-500">
            Preconditions
          </div>
          <ul className="ml-4 list-disc text-xs text-slate-700">
            {data.preconditions.map((p) => <li key={p}>{p}</li>)}
          </ul>
        </div>
      )}
      <ol className="ml-1 space-y-1">
        {data.steps.map((s) => (
          <li key={s.index} className="text-sm">
            <span className="mr-2 inline-block rounded bg-indigo-100 px-1.5 font-mono text-xs text-indigo-900">
              {s.index}
            </span>
            <span className="text-slate-900">{s.action}</span>
            {s.duration && (
              <span className="ml-2 text-xs text-slate-500">({s.duration})</span>
            )}
            {s.notes && (
              <div className="ml-7 text-xs italic text-slate-600">{s.notes}</div>
            )}
          </li>
        ))}
      </ol>
      {data.termination_criteria && data.termination_criteria.length > 0 && (
        <div className="mt-2">
          <div className="text-xs font-medium uppercase tracking-wide text-slate-500">
            Stop when
          </div>
          <ul className="ml-4 list-disc text-xs text-slate-700">
            {data.termination_criteria.map((t) => <li key={t}>{t}</li>)}
          </ul>
        </div>
      )}
    </Section>
  );
}

// ───────────────────── matrix ─────────────────────

interface MatrixCell {
  row: string;
  col: string;
  value: string;
  note?: string | null;
}
interface MatrixData {
  topic: string;
  row_axis: string;
  col_axis: string;
  cells: MatrixCell[];
}

function MatrixView({ data }: { data: MatrixData }) {
  // Pivot cells into a sparse {row: {col: cell}} grid for rendering.
  const rows = Array.from(new Set(data.cells.map((c) => c.row)));
  const cols = Array.from(new Set(data.cells.map((c) => c.col)));
  const grid = new Map<string, MatrixCell>();
  for (const c of data.cells) grid.set(`${c.row}|${c.col}`, c);

  return (
    <Section icon={<Grid3X3 className="h-4 w-4" />} title="Matrix" topic={data.topic}>
      <div className="overflow-x-auto">
        <table className="border-collapse text-xs">
          <thead>
            <tr>
              <th className="border border-slate-300 bg-slate-100 px-2 py-1 text-left text-slate-500">
                {data.row_axis} \ {data.col_axis}
              </th>
              {cols.map((col) => (
                <th
                  key={col}
                  className="border border-slate-300 bg-slate-100 px-2 py-1 text-left font-semibold"
                >
                  {col}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row}>
                <th className="border border-slate-300 bg-slate-100 px-2 py-1 text-left font-semibold">
                  {row}
                </th>
                {cols.map((col) => {
                  const cell = grid.get(`${row}|${col}`);
                  return (
                    <td
                      key={col}
                      className="border border-slate-200 px-2 py-1 align-top text-slate-700"
                    >
                      {cell ? (
                        <>
                          <div>{cell.value}</div>
                          {cell.note && (
                            <div className="text-[10px] italic text-slate-500">
                              {cell.note}
                            </div>
                          )}
                        </>
                      ) : (
                        <span className="italic text-slate-300">—</span>
                      )}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Section>
  );
}

// ───────────────────── conditional_dosing ─────────────────────

interface DoseBase {
  amount: string;
  unit: string;
  route: string;
  frequency: string;
}
interface DoseModifier {
  condition: string;
  adjustment: Partial<DoseBase>;
  rationale?: string | null;
}
interface DosingData {
  drug: string;
  species: string[];
  base_dose: DoseBase;
  modifiers?: DoseModifier[];
}

function formatDose(d: Partial<DoseBase>): string {
  return [
    d.amount && d.unit ? `${d.amount} ${d.unit}` : d.amount || "",
    d.route,
    d.frequency,
  ]
    .filter(Boolean)
    .join(" · ");
}

function DosingView({ data }: { data: DosingData }) {
  return (
    <Section icon={<Pill className="h-4 w-4" />} title="Conditional dosing" topic={data.drug}>
      <div className="space-y-2">
        <div>
          <Badge variant="neutral" className="mr-1">
            Species
          </Badge>
          {data.species.join(", ")}
        </div>
        <div>
          <Badge variant="success" className="mr-1">
            Base dose
          </Badge>
          <span className="font-mono text-sm">{formatDose(data.base_dose)}</span>
        </div>
        {data.modifiers && data.modifiers.length > 0 && (
          <div>
            <div className="text-xs font-medium uppercase tracking-wide text-slate-500">
              Modifiers
            </div>
            <ul className="ml-2 space-y-1">
              {data.modifiers.map((m, i) => (
                <li key={i} className="text-sm">
                  <Badge variant="warning" className="mr-1">
                    if {m.condition}
                  </Badge>
                  <span className="font-mono">{formatDose({ ...data.base_dose, ...m.adjustment })}</span>
                  {m.rationale && (
                    <div className="ml-3 text-xs italic text-slate-600">{m.rationale}</div>
                  )}
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </Section>
  );
}

// ───────────────────── differential ─────────────────────

type DifferentialLikelihood = "high" | "medium" | "low" | "low-medium" | "rare";
interface DifferentialItem {
  diagnosis: string;
  likelihood: DifferentialLikelihood;
  indicators?: string[];
}
interface DifferentialData {
  presentation: string;
  differentials: DifferentialItem[];
  diagnostic_priority?: string[];
}

const LIKELIHOOD_TONE: Record<DifferentialLikelihood, "success" | "warning" | "neutral" | "error" | "info"> = {
  high: "error",
  medium: "warning",
  "low-medium": "info",
  low: "neutral",
  rare: "neutral",
};

function DifferentialView({ data }: { data: DifferentialData }) {
  // Order by likelihood (high → rare) for clinical readability
  const order: DifferentialLikelihood[] = ["high", "medium", "low-medium", "low", "rare"];
  const sorted = [...data.differentials].sort(
    (a, b) => order.indexOf(a.likelihood) - order.indexOf(b.likelihood),
  );
  return (
    <Section
      icon={<Stethoscope className="h-4 w-4" />}
      title="Differential diagnosis"
      topic={data.presentation}
    >
      <ul className="space-y-1">
        {sorted.map((d, i) => (
          <li key={i} className="text-sm">
            <Badge variant={LIKELIHOOD_TONE[d.likelihood]} className="mr-1">
              {d.likelihood}
            </Badge>
            <span className="font-medium">{d.diagnosis}</span>
            {d.indicators && d.indicators.length > 0 && (
              <span className="ml-2 text-xs text-slate-600">
                ({d.indicators.join(", ")})
              </span>
            )}
          </li>
        ))}
      </ul>
      {data.diagnostic_priority && data.diagnostic_priority.length > 0 && (
        <div className="mt-2">
          <div className="text-xs font-medium uppercase tracking-wide text-slate-500">
            Tests in priority order
          </div>
          <ol className="ml-4 list-decimal text-xs text-slate-700">
            {data.diagnostic_priority.map((t) => <li key={t}>{t}</li>)}
          </ol>
        </div>
      )}
    </Section>
  );
}

// ───────────────────── correlation ─────────────────────

type Direction = "increase" | "decrease" | "no_change";
interface CorrelationEffect {
  parameter: string;
  direction?: Direction | null;
  threshold?: string | null;
}
interface CorrelationData {
  topic: string;
  trigger: string;
  effects: CorrelationEffect[];
}

const DIRECTION_ARROW: Record<Direction, string> = {
  increase: "↑",
  decrease: "↓",
  no_change: "=",
};

function CorrelationView({ data }: { data: CorrelationData }) {
  return (
    <Section icon={<Activity className="h-4 w-4" />} title="Correlation" topic={data.topic}>
      <div className="mb-2 text-sm">
        <span className="font-medium text-slate-700">Trigger:</span>{" "}
        <Badge variant="info">{data.trigger}</Badge>
      </div>
      <ul className="space-y-1">
        {data.effects.map((e, i) => (
          <li key={i} className="text-sm">
            <span className="font-mono">{e.parameter}</span>
            {e.direction && (
              <span className="ml-2 text-lg leading-none text-slate-700">
                {DIRECTION_ARROW[e.direction]}
              </span>
            )}
            {e.threshold && (
              <span className="ml-2 text-xs text-slate-500">
                threshold: {e.threshold}
              </span>
            )}
          </li>
        ))}
      </ul>
    </Section>
  );
}

// ───────────────────── life_cycle ─────────────────────

interface LifeCycleStage {
  id: string;
  location: string;
  duration?: string | null;
  description?: string | null;
}
interface LifeCycleTransition {
  from_stage: string;
  to_stage: string;
  mechanism: string;
  notes?: string | null;
}
interface LifeCycleData {
  organism: string;
  primary_host?: string | null;
  hosts?: string[];
  zoonotic?: boolean;
  stages: LifeCycleStage[];
  transitions: LifeCycleTransition[];
}

function LifeCycleView({ data }: { data: LifeCycleData }) {
  return (
    <Section icon={<Recycle className="h-4 w-4" />} title="Life cycle" topic={data.organism}>
      <div className="mb-2 flex flex-wrap items-center gap-2 text-sm">
        {data.primary_host && (
          <Badge variant="info" className="mr-1">
            primary host: {data.primary_host}
          </Badge>
        )}
        {data.hosts && data.hosts.length > 0 && (
          <span className="text-xs text-slate-600">
            hosts: {data.hosts.join(", ")}
          </span>
        )}
        {data.zoonotic && (
          <Badge variant="warning" className="ml-2">
            ⚠ zoonotic
          </Badge>
        )}
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        <div>
          <div className="text-xs font-medium uppercase tracking-wide text-slate-500">
            Stages
          </div>
          <ul className="space-y-1">
            {data.stages.map((s) => (
              <li key={s.id} className="text-sm">
                <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-xs text-slate-800">
                  {s.id}
                </span>
                <span className="ml-2 text-slate-700">@ {s.location}</span>
                {s.duration && (
                  <span className="ml-1 text-xs text-slate-500">({s.duration})</span>
                )}
                {s.description && (
                  <div className="ml-2 text-xs italic text-slate-600">
                    {s.description}
                  </div>
                )}
              </li>
            ))}
          </ul>
        </div>
        <div>
          <div className="text-xs font-medium uppercase tracking-wide text-slate-500">
            Transitions
          </div>
          <ul className="space-y-1">
            {data.transitions.map((t, i) => (
              <li key={i} className="text-sm">
                <span className="font-mono text-xs">{t.from_stage}</span>
                <span className="mx-1 text-slate-400">→</span>
                <span className="font-mono text-xs">{t.to_stage}</span>
                <span className="ml-2 text-xs text-slate-600">via {t.mechanism}</span>
                {t.notes && (
                  <div className="ml-2 text-xs italic text-slate-600">{t.notes}</div>
                )}
              </li>
            ))}
          </ul>
        </div>
      </div>
    </Section>
  );
}

// ───────────────────── geographic_distribution ─────────────────────

type GeoPrevalence = "high" | "medium" | "low" | "endemic" | "sporadic" | "absent";
interface GeoVariant {
  name: string;
  prevalence: GeoPrevalence;
  areas: string[];
}
interface GeoDistData {
  organism: string;
  scope: string;
  variants: GeoVariant[];
  legend_notes?: string | null;
}

const PREVALENCE_TONE: Record<GeoPrevalence, "error" | "warning" | "info" | "success" | "neutral"> = {
  high: "error",
  endemic: "error",
  medium: "warning",
  low: "info",
  sporadic: "neutral",
  absent: "success",
};

function GeographicDistributionView({ data }: { data: GeoDistData }) {
  return (
    <Section
      icon={<Globe className="h-4 w-4" />}
      title="Geographic distribution"
      topic={data.organism}
    >
      <div className="mb-2 text-xs text-slate-600">
        Scope: <span className="font-medium">{data.scope}</span>
      </div>
      <div className="space-y-3">
        {data.variants.map((v) => (
          <div key={v.name}>
            <div className="mb-1 flex items-center gap-2">
              <span className="text-sm font-medium">
                {v.name === "primary" ? data.organism : `${data.organism} — ${v.name}`}
              </span>
              <Badge variant={PREVALENCE_TONE[v.prevalence]}>{v.prevalence}</Badge>
            </div>
            <div className="flex flex-wrap gap-1">
              {v.areas.map((area) => (
                <span
                  key={area}
                  className="rounded bg-slate-100 px-1.5 py-0.5 text-xs text-slate-700"
                >
                  {area}
                </span>
              ))}
            </div>
          </div>
        ))}
      </div>
      {data.legend_notes && (
        <div className="mt-2 text-xs italic text-slate-600">
          {data.legend_notes}
        </div>
      )}
    </Section>
  );
}
