/**
 * Phase 3 Sprint 5 — Defence demo Details / Trace view.
 *
 * The reviewer flow:
 *   1. ask a question in /chat
 *   2. wait for the assistant bubble to finish
 *   3. click Details under the answer
 *   4. new tab opens at /chat/trace/:id
 *   5. see four sections (Query / Phase 2 / Phase 3 / Phase 4 / Answer)
 *
 * We assert the structural shape — the Trace tab loads cleanly with
 * recognisable section headings. Content depth (Cypher panel, lifecycle
 * table) varies per query and is covered by unit tests / manual
 * inspection during the defence.
 */
import { expect, test } from "@playwright/test";

test.describe("Chat Trace — defence-demo Details view", () => {
  test("Details button captures the trace and the new tab renders phase sections", async ({
    page,
    context,
  }) => {
    await page.goto("/chat");
    // Use hybrid mode so all three phases populate the trace.
    await page.getByTestId("retrieval-mode-select").selectOption("hybrid");

    await page
      .getByTestId("chat-input")
      .fill("Які препарати використовувати для дегельмінтизації собак?");
    await page.getByTestId("chat-send").click();

    const asst = page.getByTestId("chat-msg-assistant").last();
    await expect(asst).toHaveAttribute("data-state", /complete|refused/, {
      timeout: 60_000,
    });

    const details = asst.getByTestId("chat-msg-details");
    await expect(details).toBeVisible();

    // Open the new tab and grab it
    const [tracePage] = await Promise.all([
      context.waitForEvent("page"),
      details.click(),
    ]);
    await tracePage.waitForLoadState("domcontentloaded");

    // Four phase sections + Query + Answer
    await expect(tracePage.getByText("How VetDoc answered your query")).toBeVisible({
      timeout: 5_000,
    });
    await expect(tracePage.getByText(/Phase 2 — Vector retrieval/)).toBeVisible();
    await expect(tracePage.getByText(/Phase 3 — GraphRAG/)).toBeVisible();
    await expect(tracePage.getByText(/Phase 4 — Corpus lifecycle/)).toBeVisible();
    await expect(tracePage.getByText(/^Answer$/)).toBeVisible();
  });
});
