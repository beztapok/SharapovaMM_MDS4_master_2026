import { Pill, Plus, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useTaxonomy, usePatchMetadata } from "@/api/chunks";
import type {
  Chunk,
  ChunkMetadataPatch,
  DrugMention,
} from "@/types/chunk";

interface MetadataEditorProps {
  chunk: Chunk;
  documentId: string;
  onSaved?: () => void;
}

type Tab = "basic" | "drugs" | "advanced";

export function MetadataEditor({ chunk, documentId, onSaved }: MetadataEditorProps) {
  const { data: taxonomy } = useTaxonomy();
  const patch = usePatchMetadata(documentId);

  const [tab, setTab] = useState<Tab>("basic");
  const [species, setSpecies] = useState<string[]>(chunk.metadata?.species ?? []);
  const [topicsInput, setTopicsInput] = useState<string>(
    (chunk.metadata?.topics ?? []).join(", "),
  );
  const [drugs, setDrugs] = useState<DrugMention[]>(chunk.metadata?.drugs ?? []);
  const [confidence, setConfidence] = useState<number>(
    chunk.metadata?.confidence ?? 0,
  );
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setSpecies(chunk.metadata?.species ?? []);
    setTopicsInput((chunk.metadata?.topics ?? []).join(", "));
    setDrugs(chunk.metadata?.drugs ?? []);
    setConfidence(chunk.metadata?.confidence ?? 0);
    setError(null);
  }, [chunk.id]);

  const toggleSpecies = (s: string) => {
    setSpecies((prev) =>
      prev.includes(s) ? prev.filter((x) => x !== s) : [...prev, s],
    );
  };

  const submit = async () => {
    setError(null);
    const payload: ChunkMetadataPatch = {
      species,
      topics: topicsInput.split(",").map((t) => t.trim()).filter(Boolean),
      drugs,
      confidence,
    };
    try {
      await patch.mutateAsync({ chunk_id: chunk.id, payload });
      onSaved?.();
    } catch (e: any) {
      const detail = e?.response?.data?.detail ?? e?.message ?? "Save failed";
      setError(typeof detail === "string" ? detail : JSON.stringify(detail));
    }
  };

  return (
    <div className="space-y-4">
      <Tabs tab={tab} onChange={setTab} />

      {tab === "basic" && (
        <div className="space-y-4">
          <Field label="Species (canonicalized — Phase 3 graph node identifiers)">
            <div className="flex flex-wrap gap-1.5">
              {(taxonomy?.species ?? []).map((s) => {
                const active = species.includes(s);
                return (
                  <button
                    key={s}
                    type="button"
                    onClick={() => toggleSpecies(s)}
                    className={
                      "rounded-full border px-2.5 py-0.5 text-xs transition-colors " +
                      (active
                        ? "border-emerald-500 bg-emerald-50 text-emerald-700"
                        : "border-slate-200 bg-white text-slate-600 hover:border-slate-300")
                    }
                  >
                    {s}
                  </button>
                );
              })}
            </div>
            <p className="mt-1 text-[11px] text-slate-500">
              Raw labels (кіт, кошка, feline) are normalized server-side; this list shows the canonical set.
            </p>
          </Field>

          <Field label="Topics (free tags, comma-separated)">
            <Input
              value={topicsInput}
              onChange={(e) => setTopicsInput(e.target.value)}
              placeholder="pharmacology, emergency, surgery"
            />
          </Field>

          <Field label={`Confidence (0–1) — currently ${confidence.toFixed(2)}`}>
            <input
              type="range"
              min={0}
              max={1}
              step={0.05}
              value={confidence}
              onChange={(e) => setConfidence(parseFloat(e.target.value))}
              className="w-full"
            />
            <p className="mt-1 text-[11px] text-slate-500">
              1.0 = manually verified. Below 0.5 chunks won't make it into the head Chroma collection.
            </p>
          </Field>
        </div>
      )}

      {tab === "drugs" && (
        <DrugsEditor
          drugs={drugs}
          categories={taxonomy?.drug_categories ?? []}
          onChange={setDrugs}
        />
      )}

      {tab === "advanced" && (
        <div className="rounded-md border border-dashed border-slate-300 bg-slate-50 p-4 text-sm text-slate-600">
          <div className="font-medium text-slate-800">Conditions & Relations</div>
          <p className="mt-1">
            Reserved for Phase 3. The data shape (`relations[]` with from/to/relation) is already
            stored — it can be filled here later, or auto-populated by an LLM in Phase 3 without re-indexing.
          </p>
        </div>
      )}

      {error && (
        <div className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">
          {error}
        </div>
      )}

      <div className="flex items-center justify-end gap-2">
        <Button variant="outline" onClick={() => onSaved?.()}>
          Cancel
        </Button>
        <Button onClick={submit} disabled={patch.isPending}>
          {patch.isPending ? "Saving…" : "Save metadata"}
        </Button>
      </div>
    </div>
  );
}

function Tabs({ tab, onChange }: { tab: Tab; onChange: (t: Tab) => void }) {
  const items: { id: Tab; label: string }[] = [
    { id: "basic", label: "Basic" },
    { id: "drugs", label: "Drugs & Dosages" },
    { id: "advanced", label: "Conditions & Relations" },
  ];
  return (
    <div className="flex gap-1 border-b border-slate-200">
      {items.map((item) => (
        <button
          key={item.id}
          type="button"
          onClick={() => onChange(item.id)}
          className={
            "px-3 py-1.5 text-sm border-b-2 -mb-px " +
            (tab === item.id
              ? "border-slate-900 text-slate-900 font-medium"
              : "border-transparent text-slate-500 hover:text-slate-700")
          }
        >
          {item.label}
        </button>
      ))}
    </div>
  );
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <label className="mb-1.5 block text-xs font-medium text-slate-600">{label}</label>
      {children}
    </div>
  );
}

function DrugsEditor({
  drugs,
  categories,
  onChange,
}: {
  drugs: DrugMention[];
  categories: string[];
  onChange: (next: DrugMention[]) => void;
}) {
  const addDrug = () =>
    onChange([
      ...drugs,
      {
        name_en: "",
        name_uk: "",
        category: categories[0] ?? "other",
        mentioned_as: "indication",
      },
    ]);

  const update = (i: number, patch: Partial<DrugMention>) =>
    onChange(drugs.map((d, idx) => (idx === i ? { ...d, ...patch } : d)));

  const remove = (i: number) => onChange(drugs.filter((_, idx) => idx !== i));

  return (
    <div className="space-y-3">
      {drugs.length === 0 && (
        <p className="rounded-md border border-dashed border-slate-300 p-3 text-sm text-slate-500">
          No drugs recorded for this chunk.
        </p>
      )}
      {drugs.map((d, i) => (
        <div key={i} className="grid grid-cols-1 gap-2 rounded-md border border-slate-200 p-3 md:grid-cols-[1fr_1fr_180px_180px_auto]">
          <Input
            value={d.name_en}
            onChange={(e) => update(i, { name_en: e.target.value })}
            placeholder="name_en (e.g. amoxicillin)"
          />
          <Input
            value={d.name_uk ?? ""}
            onChange={(e) => update(i, { name_uk: e.target.value })}
            placeholder="name_uk (е.g. амоксицилін)"
          />
          <select
            value={d.category}
            onChange={(e) => update(i, { category: e.target.value })}
            className="h-9 rounded-md border border-slate-300 bg-white px-2 text-sm"
          >
            {categories.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
          <select
            value={d.mentioned_as}
            onChange={(e) =>
              update(i, { mentioned_as: e.target.value as DrugMention["mentioned_as"] })
            }
            className="h-9 rounded-md border border-slate-300 bg-white px-2 text-sm"
          >
            {["dosage", "contraindication", "indication", "interaction", "side_effect"].map(
              (m) => (
                <option key={m} value={m}>
                  {m}
                </option>
              ),
            )}
          </select>
          <Button variant="ghost" size="icon" onClick={() => remove(i)} aria-label="Remove">
            <Trash2 className="h-4 w-4 text-slate-400 hover:text-red-600" />
          </Button>
        </div>
      ))}
      <Button variant="outline" size="sm" onClick={addDrug}>
        <Plus className="h-4 w-4" /> Add drug
      </Button>
      <p className="text-xs text-slate-500">
        <Pill className="mr-1 inline-block h-3 w-3" />
        Dosages (drug × species × dose range) are entered in a follow-up flow; left out of the
        Phase 1 MVP form.
      </p>
    </div>
  );
}
