/**
 * Phase 4 Sprint 5 — /curate/taxonomy UI e2e.
 *
 * Curator self-tuning flow (UC4):
 *   1. Seed a synthetic pending suggestion via psycopg.
 *   2. AppShell taxonomy badge appears.
 *   3. /curate/taxonomy lists the cluster.
 *   4. Curator overrides canonical via dialog.
 *   5. Approve → status flips, aliases written, badge count drops.
 *   6. Cross-check the GET endpoint to confirm approved_canonical.
 *
 * Plus a reject-with-note flow.
 *
 * Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-10 + UC4 + AC-9.
 */
import { execSync } from "node:child_process";
import { expect, test } from "@playwright/test";

function seedTaxonomySuggestion(
  kind: "condition" | "drug" = "condition",
): string {
  const out = execSync(
    `docker compose exec -T agent-api uv run python /app/scripts/seed_e2e_taxonomy_suggestion.py --kind ${kind}`,
    { encoding: "utf-8" },
  );
  const uuid = out
    .split("\n")
    .map((s) => s.trim())
    .filter((s) =>
      /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(s),
    )
    .pop();
  if (!uuid) {
    throw new Error(
      `Could not extract suggestion id from seed output:\n${out}`,
    );
  }
  return uuid;
}

function cleanupTaxonomy(suggestionId: string): void {
  try {
    execSync(
      `docker compose exec -T postgres psql -U vetdoc -d vetdoc -c "DELETE FROM taxonomy_aliases_dynamic WHERE created_by_suggestion_id='${suggestionId}'; DELETE FROM taxonomy_suggestions WHERE id='${suggestionId}';"`,
      { stdio: "ignore" },
    );
  } catch {
    /* best-effort */
  }
}

test.describe("Phase 4 Sprint 5 — /curate/taxonomy curator UI", () => {
  test("seed → AppShell badge → list → override canonical → approve → aliases persisted", async ({
    page,
    request,
  }) => {
    const suggestionId = seedTaxonomySuggestion("condition");

    try {
      // ── 1. AppShell badge appears (pending count > 0) ────────────────
      await page.goto("/documents");
      const badge = page.getByTestId("appshell-taxonomy-badge");
      await expect(badge).toBeVisible({ timeout: 15_000 });

      // ── 2. Click badge → /curate/taxonomy ───────────────────────────
      await badge.click();
      await expect(page).toHaveURL(/\/curate\/taxonomy/);

      // ── 3. List shows the cluster card ──────────────────────────────
      const list = page.getByTestId("taxonomy-list");
      await expect(list).toBeVisible({ timeout: 10_000 });
      const card = page.locator(
        `[data-testid="cluster-card"][data-suggestion-id="${suggestionId}"]`,
      );
      await expect(card).toBeVisible();

      // ── 4. Override canonical via dialog ─────────────────────────────
      await card.getByTestId("edit-canonical-open").click();
      const input = page.getByTestId("edit-canonical-input");
      await expect(input).toBeVisible();
      await input.fill("e2e-curator-canonical");
      await page.getByTestId("edit-canonical-save").click();
      // Card now shows the overridden value.
      await expect(
        card.getByTestId("canonical-display"),
      ).toHaveText("e2e-curator-canonical");

      // ── 5. Approve cluster — the card disappears from the default
      //      status=pending filter (approved row is filtered out). Wait
      //      for the card to detach, then cross-check via API.
      await card.getByTestId("approve-cluster").click();
      await expect(card).toBeHidden({ timeout: 10_000 });

      // ── 6. Cross-check via API ──────────────────────────────────────
      const detail = await request.get(
        `/api/agent/taxonomy-suggestions/${suggestionId}`,
      );
      expect(detail.ok()).toBeTruthy();
      const json = await detail.json();
      expect(json.status).toBe("approved");
      expect(json.approved_canonical).toBe("e2e-curator-canonical");

      // ── 7. Alias rows landed in taxonomy_aliases_dynamic ────────────
      const aliasRows = execSync(
        `docker compose exec -T postgres psql -U vetdoc -d vetdoc -At -c "SELECT raw_value FROM taxonomy_aliases_dynamic WHERE created_by_suggestion_id='${suggestionId}' ORDER BY raw_value"`,
        { encoding: "utf-8" },
      )
        .trim()
        .split("\n")
        .filter(Boolean);
      // All three cluster members should be aliased.
      expect(aliasRows.length).toBe(3);
    } finally {
      cleanupTaxonomy(suggestionId);
    }
  });

  test("reject flow requires a note and flips status to rejected", async ({
    page,
    request,
  }) => {
    const suggestionId = seedTaxonomySuggestion("drug");

    try {
      await page.goto("/curate/taxonomy?kind=drug");
      const card = page.locator(
        `[data-testid="cluster-card"][data-suggestion-id="${suggestionId}"]`,
      );
      await expect(card).toBeVisible({ timeout: 15_000 });

      await card.getByTestId("reject-cluster").click();

      // Empty note → client-side guard before any backend hit.
      await card.getByTestId("reject-confirm").click();
      await expect(card.getByTestId("cluster-error")).toBeVisible();

      // Provide a note.
      await card
        .getByTestId("reject-note")
        .fill("e2e — distinct drugs, mining over-grouped");
      await card.getByTestId("reject-confirm").click();

      // Rejected row falls out of the default status=pending filter.
      await expect(card).toBeHidden({ timeout: 10_000 });

      const detail = await request.get(
        `/api/agent/taxonomy-suggestions/${suggestionId}`,
      );
      const json = await detail.json();
      expect(json.status).toBe("rejected");
      expect(json.note).toContain("e2e");
    } finally {
      cleanupTaxonomy(suggestionId);
    }
  });
});
