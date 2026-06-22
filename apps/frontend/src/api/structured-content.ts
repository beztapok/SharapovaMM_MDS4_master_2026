import { useMutation, useQueryClient } from "@tanstack/react-query";
import { apiClient } from "./client";

export interface StructureUpdateResult {
  chunk_id: string;
  kind: string;
  children_regenerated: number;
}

/** PATCH /chunks/{id}/structure — curator-edit the JSON of a structured-content
 *  master chunk. Backend strict-validates against the kind schema; on success
 *  returns the new children count. We invalidate the chunks list so the table
 *  reloads with the regenerated children. */
export function useUpdateChunkStructure(documentId: string | undefined) {
  const qc = useQueryClient();
  return useMutation<
    StructureUpdateResult,
    Error,
    { chunk_id: string; structure: Record<string, unknown> }
  >({
    mutationFn: async (vars) => {
      const { data } = await apiClient.patch<StructureUpdateResult>(
        `/chunks/${vars.chunk_id}/structure`,
        { structure: vars.structure },
      );
      return data;
    },
    onSuccess: () => {
      if (documentId) {
        qc.invalidateQueries({ queryKey: ["chunks", documentId] });
      }
    },
  });
}
