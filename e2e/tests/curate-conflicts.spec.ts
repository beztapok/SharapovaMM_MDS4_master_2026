/**
 * Phase 4 Sprint 4 — /curate/conflicts UI e2e.
 *
 * Curator workflow:
 *   1. Seed a synthetic conflict via scripts/seed_e2e_conflict.py.
 *   2. AppShell badge appears (pending count > 0); click → /curate/conflicts.
 *   3. List page shows the seeded card; click → detail.
 *   4. Detail page renders bilateral side-by-side + form.
 *   5. Submit bilateral (existing=archive, incoming=current).
 *   6. Verify the GET /api/agent/conflicts/{id} now returns status=resolved.
 *   7. Clean up.
 *
 * Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-8.
 */
import { execSync } from "node:child_process";
import { expect, test } from "@playwright/test";

function seedConflict(status: "pending" | "auto_resolved" = "pending"): string {
  const out = execSync(
    `docker compose exec -T agent-api uv run python /app/scripts/seed_e2e_conflict.py --status ${status}`,
    { encoding: "utf-8" },
  );
  // The script may print a "Bytecode compiled …" warm-up line on the first
  // call inside the container. Grab the last UUID-looking line.
  const uuid = out
    .split("\n")
    .map((s) => s.trim())
    .filter((s) => /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(s))
    .pop();
  if (!uuid) {
    throw new Error(`Could not extract conflict id from seed output:\n${out}`);
  }
  return uuid;
}

function cleanupConflict(id: string): void {
  try {
    execSync(
      `docker compose exec -T postgres psql -U vetdoc -d vetdoc -c "DELETE FROM conflict_reviews WHERE id='${id}';"`,
      { stdio: "ignore" },
    );
  } catch {
    /* best-effort cleanup */
  }
}

test.describe("Phase 4 Sprint 4 — /curate/conflicts curator UI", () => {
  test("seed → AppShell badge → list → detail → bilateral resolve → resolved", async ({
    page,
    request,
  }) => {
    const conflictId = seedConflict("pending");

    try {
      // ── 1. AppShell badge appears (pending count) ─────────────────────
      await page.goto("/documents");
      const badge = page.getByTestId("appshell-conflicts-badge");
      await expect(badge).toBeVisible({ timeout: 15_000 });

      // ── 2. Click badge → list page ────────────────────────────────────
      await badge.click();
      await expect(page).toHaveURL(/\/curate\/conflicts/);

      // ── 3. List renders the seeded card ───────────────────────────────
      const list = page.getByTestId("conflicts-list");
      await expect(list).toBeVisible({ timeout: 10_000 });
      const card = list.locator(`a[href="/curate/conflicts/${conflictId}"]`);
      await expect(card).toBeVisible();

      // ── 4. Click card → detail page ───────────────────────────────────
      await card.click();
      await expect(page).toHaveURL(new RegExp(`/curate/conflicts/${conflictId}$`));

      // Bilateral panels render
      await expect(page.getByTestId("conflict-side-existing")).toBeVisible();
      await expect(page.getByTestId("conflict-side-incoming")).toBeVisible();

      // ── 5. Submit bilateral: existing → archive, incoming → current ───
      await page.getByTestId("existing-action-select").selectOption("archive");
      await page.getByTestId("incoming-action-select").selectOption("current");
      await page
        .getByTestId("resolve-note")
        .fill("e2e — newer overrides older");
      await page.getByTestId("apply-decision").click();

      // ── 6. Status badge flips to "Resolved" + form swaps to banner ────
      await expect(page.getByTestId("conflict-status-badge")).toHaveText(
        /Resolved/,
        { timeout: 10_000 },
      );
      await expect(page.getByTestId("conflict-terminal-banner")).toBeVisible();

      // ── 7. Verify via direct GET — defensive: not just a UI illusion ──
      const detail = await request.get(`/api/agent/conflicts/${conflictId}`);
      expect(detail.ok()).toBeTruthy();
      const json = await detail.json();
      expect(json.status).toBe("resolved");
      expect(json.resolution).toEqual({
        existing_action: "archive",
        incoming_action: "current",
      });
      expect(json.note).toBe("e2e — newer overrides older");
    } finally {
      cleanupConflict(conflictId);
    }
  });

  test("dismiss flow requires a note and flips status to dismissed", async ({
    page,
    request,
  }) => {
    const conflictId = seedConflict("pending");

    try {
      await page.goto(`/curate/conflicts/${conflictId}`);
      // Wait for the detail data to load (side panel only renders after
      // useConflictDetail resolves) before touching the form.
      await expect(page.getByTestId("conflict-side-existing")).toBeVisible({
        timeout: 15_000,
      });
      await expect(page.getByTestId("bilateral-resolution-form")).toBeVisible();

      // Open the dismiss accordion.
      await page.getByTestId("dismiss-details").click();

      // Try to dismiss with empty note → client-side guard message.
      await page.getByTestId("dismiss-confirm").click();
      await expect(page.getByTestId("resolve-error")).toBeVisible();

      // Provide a note → submit.
      await page
        .getByTestId("dismiss-note")
        .fill("e2e — false positive, taxonomy alias missing");
      await page.getByTestId("dismiss-confirm").click();

      await expect(page.getByTestId("conflict-status-badge")).toHaveText(
        /Dismissed/,
        { timeout: 10_000 },
      );

      // Cross-check via API.
      const detail = await request.get(`/api/agent/conflicts/${conflictId}`);
      const json = await detail.json();
      expect(json.status).toBe("dismissed");
      expect(json.note).toContain("e2e");
    } finally {
      cleanupConflict(conflictId);
    }
  });
});
