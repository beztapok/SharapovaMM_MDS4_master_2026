import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiClient } from "./client";
import type {
  CorrectionRule,
  CorrectionRulesList,
  RuleAction,
  RuleCondition,
} from "@/types/correction-rules";

export const correctionRulesKeys = {
  all: ["correction-rules"] as const,
};

export function useCorrectionRules() {
  return useQuery<CorrectionRulesList>({
    queryKey: correctionRulesKeys.all,
    queryFn: async () =>
      (await apiClient.get<CorrectionRulesList>("/correction-rules")).data,
  });
}

export interface CreateRulePayload {
  condition: RuleCondition;
  action: RuleAction;
  description: string;
  is_active?: boolean;
}

export function useCreateRule() {
  const qc = useQueryClient();
  return useMutation<CorrectionRule, Error, CreateRulePayload>({
    mutationFn: async (body) => {
      const { data } = await apiClient.post<CorrectionRule>(
        "/correction-rules",
        body,
      );
      return data;
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: correctionRulesKeys.all }),
  });
}

export interface UpdateRulePayload {
  description?: string;
  is_active?: boolean;
  condition?: RuleCondition;
  action?: RuleAction;
}

export function useUpdateRule(ruleId: string) {
  const qc = useQueryClient();
  return useMutation<CorrectionRule, Error, UpdateRulePayload>({
    mutationFn: async (body) => {
      const { data } = await apiClient.patch<CorrectionRule>(
        `/correction-rules/${ruleId}`,
        body,
      );
      return data;
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: correctionRulesKeys.all }),
  });
}

export function useDeleteRule() {
  const qc = useQueryClient();
  return useMutation<void, Error, string>({
    mutationFn: async (ruleId) => {
      await apiClient.delete(`/correction-rules/${ruleId}`);
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: correctionRulesKeys.all }),
  });
}
