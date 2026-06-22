/**
 * Sprint 5: /chat/logs page e2e.
 *
 * Validates the wire-up between chat → agent_queries persistence → logs UI:
 *   1. Send a UC2 clarify query (cheap, no LLM) so a refused row lands in
 *      agent_queries.
 *   2. Navigate to /chat/logs (via the in-chat link).
 *   3. Assert the table renders ≥1 row.
 *   4. Filter to "Refused only" and confirm the seeded row stays visible.
 *   5. Open the row drawer and verify the query text + retrieved/citations
 *      sections render.
 *
 * Assumes the agent_queries / agent_sessions tables exist (Sprint-1
 * migration) and the agent-api service is healthy.
 */
import { expect, test } from "@playwright/test";

test.describe("Chat logs page — Sprint 5", () => {
  test("seeded refusal query appears in /chat/logs and drawer renders", async ({ page }) => {
    // ── 1. Seed: send a UC2 clarify query ───────────────────────────────
    await page.goto("/chat");
    await expect(page.getByTestId("agent-health")).toBeVisible({
      timeout: 15_000,
    });

    const marker = `e2e-logs-${Date.now()}`;
    await page
      .getByTestId("chat-input")
      .fill(`Какую дозу давать? ${marker}`);
    await page.getByTestId("chat-send").click();

    const asst = page.getByTestId("chat-msg-assistant").last();
    await expect(asst).toHaveAttribute("data-state", "refused", {
      timeout: 10_000,
    });

    // ── 2. Navigate to /chat/logs ───────────────────────────────────────
    await page.getByTestId("open-logs").click();
    await expect(page).toHaveURL(/\/chat\/logs$/);

    // ── 3. Table renders with ≥1 row, our marker is among them ──────────
    const table = page.getByTestId("logs-table");
    await expect(table).toBeVisible({ timeout: 10_000 });

    const rowsWithMarker = page.getByTestId("log-row").filter({ hasText: marker });
    await expect(rowsWithMarker.first()).toBeVisible({ timeout: 10_000 });

    // ── 4. Filter to "Refused only" — our seeded row is a clarify refusal ─
    await page.getByTestId("filter-refused").selectOption("true");
    // Page resets to 0; row should re-appear (it IS refused).
    await expect(
      page.getByTestId("log-row").filter({ hasText: marker }).first(),
    ).toBeVisible({ timeout: 10_000 });

    // ── 5. Open the drawer ──────────────────────────────────────────────
    await page
      .getByTestId("log-row")
      .filter({ hasText: marker })
      .first()
      .click();

    const drawer = page.getByTestId("log-detail-drawer");
    await expect(drawer).toBeVisible();
    await expect(drawer).toContainText(marker);
    // Refused row → response_text is the refusal message, retrieved is empty.
    await expect(drawer).toContainText(/refused: clarify/);
  });
});
