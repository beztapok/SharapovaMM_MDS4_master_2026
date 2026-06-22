/**
 * Phase 4 Sprint 0 — LifecycleForm e2e (deferred to Sprint 4 per plan §8).
 *
 * Validates the curator can set/clear lifecycle metadata via the inline
 * form on /documents/:id and that the "Lifecycle complete" badge appears
 * once all three required fields (year + edition + authority_level) are
 * filled.
 *
 * Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-1, §UI.
 */
import { execSync } from "node:child_process";
import { expect, test } from "@playwright/test";

function pickAnyDocId(): string {
  const out = execSync(
    `docker compose exec -T postgres psql -U vetdoc -d vetdoc -At -c "SELECT id FROM documents ORDER BY created_at DESC LIMIT 1;"`,
    { encoding: "utf-8" },
  );
  const id = out.trim();
  if (!id) throw new Error("No documents in DB — upload one before running this test.");
  return id;
}

function snapshotLifecycle(docId: string): Record<string, string | null> {
  const out = execSync(
    `docker compose exec -T postgres psql -U vetdoc -d vetdoc -At -F$'\t' -c "SELECT published_year, edition, authority_level, publisher FROM documents WHERE id='${docId}';"`,
    { encoding: "utf-8" },
  );
  const [year, edition, authority, publisher] = out.trim().split("\t");
  return {
    published_year: year || null,
    edition: edition || null,
    authority_level: authority || null,
    publisher: publisher || null,
  };
}

function restoreLifecycle(
  docId: string,
  snap: Record<string, string | null>,
): void {
  const set = (col: string, v: string | null) =>
    v === null ? `${col}=NULL` : `${col}='${v.replace(/'/g, "''")}'`;
  const sql = `UPDATE documents SET ${set("published_year", snap.published_year)}, ${set("edition", snap.edition)}, ${set("authority_level", snap.authority_level)}, ${set("publisher", snap.publisher)} WHERE id='${docId}';`;
  try {
    execSync(
      `docker compose exec -T postgres psql -U vetdoc -d vetdoc -c "${sql}"`,
      { stdio: "ignore" },
    );
  } catch {
    /* best effort */
  }
}

test.describe("Phase 4 Sprint 0 — LifecycleForm on DocumentDetail", () => {
  test("fill year + edition + authority → 'Lifecycle complete' badge appears", async ({
    page,
  }) => {
    const docId = pickAnyDocId();
    const snap = snapshotLifecycle(docId);

    try {
      await page.goto(`/documents/${docId}`);
      const card = page.getByText("Lifecycle metadata");
      await expect(card).toBeVisible({ timeout: 10_000 });

      // LifecycleForm's <Field> wrapper renders `<label><span>{name}</span>
      // <control/></label>`. Playwright's getByLabel struggles with this
      // shape for <select> (textContent includes option labels). Match by
      // the label's exact span text, then drill into the nested control.
      const labelFor = (name: string) =>
        page.locator(`label:has(> span:text-is("${name}"))`);

      await labelFor("Published year").locator("input").fill("2024");
      await labelFor("Edition").locator("input").fill("3rd e2e");
      await labelFor("Authority level")
        .locator("select")
        .selectOption("guideline");
      await labelFor("Publisher").locator("input").fill("E2E Press");

      await page.getByRole("button", { name: "Save", exact: true }).click();

      // After save, polled doc-detail query picks up the new values and the
      // "Lifecycle complete" badge appears.
      await expect(page.getByText("Lifecycle complete")).toBeVisible({
        timeout: 10_000,
      });

      // Reset button should be disabled when no unsaved diff.
      await expect(page.getByText("No unsaved changes")).toBeVisible();
    } finally {
      restoreLifecycle(docId, snap);
    }
  });
});
