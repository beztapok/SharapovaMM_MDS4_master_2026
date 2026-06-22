/**
 * Sprint 4: ChatPage happy path through the live stack.
 *
 * Validates the end-to-end Phase 2 wire-up by:
 *   1. opening /chat
 *   2. typing a UC1 question (RU input → UA output per FR-4)
 *   3. waiting for the streamed assistant bubble to complete
 *   4. asserting the answer is non-empty
 *   5. asserting at least one grounded citation appears with a deep-link
 *      into Phase 1 parse-review
 *   6. asserting an UNRELATED clarify trigger surfaces the refusal banner
 *
 * Assumes the worm-control doc (c8333f56) is already pushed to Chroma —
 * see specs/phase-2-rag/plan.md §0 pre-flight.
 */
import { expect, test } from "@playwright/test";

test.describe("Chat page — Phase 2 happy path", () => {
  test("UC1 dog deworming question gets streamed answer with grounded source", async ({ page }) => {
    await page.goto("/chat");

    // Page header sanity — confirms /chat resolves to ChatPage (not 404).
    await expect(page.getByTestId("agent-health")).toBeVisible({ timeout: 15_000 });

    const input = page.getByTestId("chat-input");
    await input.fill("Какие препараты использовать для дегельминтизации собак?");
    await page.getByTestId("chat-send").click();

    // User bubble appears immediately.
    await expect(page.getByTestId("chat-msg-user")).toContainText("дегельминтизации собак");

    // Assistant bubble starts in streaming state.
    const asst = page.getByTestId("chat-msg-assistant").last();
    await expect(asst).toBeVisible();

    // Wait until streaming completes (state attribute flips to "complete").
    await expect(asst).toHaveAttribute("data-state", "complete", {
      timeout: 45_000,
    });

    // Answer body has substantial content (>200 chars roughly = solid answer).
    const body = asst.getByTestId("chat-msg-body");
    await expect(body).toBeVisible();
    const text = await body.innerText();
    expect(text.length).toBeGreaterThan(200);

    // At least one citation row + at least one open-link.
    const citationRows = asst.getByTestId("citation-row");
    expect(await citationRows.count()).toBeGreaterThan(0);

    const openLinks = asst.getByTestId("citation-link");
    expect(await openLinks.count()).toBeGreaterThan(0);

    // First open-link points into parse-review with a page param.
    const href = await openLinks.first().getAttribute("href");
    expect(href).toMatch(/\/documents\/[0-9a-f-]+\/parse-review\?page=\d+/);
  });

  test("UC2 ambiguous question surfaces refusal banner without LLM call", async ({ page }) => {
    await page.goto("/chat");

    await page.getByTestId("chat-input").fill("Какую дозу давать?");
    await page.getByTestId("chat-send").click();

    const asst = page.getByTestId("chat-msg-assistant").last();
    await expect(asst).toHaveAttribute("data-state", "refused", { timeout: 10_000 });

    const banner = asst.getByTestId("refusal-banner");
    await expect(banner).toBeVisible();
    await expect(banner).toHaveAttribute("data-reason", "clarify");
    // Clarify message lists the three required fields.
    await expect(banner).toContainText(/Який вид тварини|species/i);
  });
});
