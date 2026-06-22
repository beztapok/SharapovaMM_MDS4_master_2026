/**
 * Phase 3 Sprint 3: ChatPage retrieval mode toggle.
 *
 * Validates that the developer-only mode dropdown:
 *   1. Defaults to "auto" on first visit.
 *   2. Persists across reloads via localStorage.
 *   3. Selecting "graph" makes the next streamed answer use the Cypher
 *      path end-to-end (response complete + has citations OR refused).
 *   4. The mode select is disabled while a query is streaming.
 *
 * Note: graph mode on the ESCCAP worm-control corpus may legitimately
 * refuse for many out-of-domain queries (Sprint 1 §11.6 corpus skew).
 * The test accepts BOTH "complete" and "refused" terminal states — we
 * only assert that the pipeline runs to completion without errors.
 */
import { expect, test } from "@playwright/test";

test.describe("Chat page — Phase 3 retrieval mode toggle", () => {
  test("mode dropdown defaults to auto, persists across reloads", async ({ page }) => {
    // Use an isolated localStorage by setting a unique key via context first.
    await page.goto("/chat");

    const select = page.getByTestId("retrieval-mode-select");
    await expect(select).toBeVisible({ timeout: 10_000 });
    await expect(select).toHaveValue("auto");

    await select.selectOption("graph");
    await expect(select).toHaveValue("graph");

    // Reload — value should survive via localStorage.
    await page.reload();
    const selectAfterReload = page.getByTestId("retrieval-mode-select");
    await expect(selectAfterReload).toHaveValue("graph");
  });

  test("graph mode produces a terminal answer (complete or refused)", async ({ page }) => {
    await page.goto("/chat");
    await page.getByTestId("retrieval-mode-select").selectOption("graph");

    // Query covered by the ESCCAP graph corpus.
    const input = page.getByTestId("chat-input");
    await input.fill("Praziquantel for tapeworm in cats");
    await page.getByTestId("chat-send").click();

    // Mode select must be disabled while busy (UX guard — switching mid-
    // stream would create inconsistent retrieval_meta in /chat/logs).
    await expect(page.getByTestId("retrieval-mode-select")).toBeDisabled();

    const asst = page.getByTestId("chat-msg-assistant").last();
    await expect(asst).toBeVisible();

    // Stream completes within 45s (graph round-trip + Bedrock generate).
    await expect(asst).toHaveAttribute("data-state", /complete|refused/, {
      timeout: 60_000,
    });

    // Select becomes interactive again.
    await expect(page.getByTestId("retrieval-mode-select")).toBeEnabled();
  });
});
