/**
 * Sprint 6: multi-turn conversational memory (UC6 follow-up dialogue).
 *
 * Validates the full Sprint 6 wire-up:
 *   1. Turn 1 ("Какие препараты для дегельминтизации собак?") — get an
 *      answer, session UUID lands in localStorage.
 *   2. Turn 2 ("А какая дозировка?") — this on its own would trip the
 *      clarify-refusal (no species/drug), but with conversation history
 *      from turn 1 the server must skip clarify and let the LLM answer.
 *   3. Refresh the page → localStorage keeps session_id → turn 3 also
 *      treats the conversation as a follow-up.
 *
 * Assumes the worm-control corpus (c8333f56) is pushed (same precondition
 * as chat-basic.spec.ts).
 */
import { expect, test } from "@playwright/test";

test.describe("Chat — Sprint 6 multi-turn memory", () => {
  test("follow-up question reuses prior species/drug context (no clarify)", async ({
    page,
  }) => {
    await page.goto("/chat");
    await expect(page.getByTestId("agent-health")).toBeVisible({
      timeout: 15_000,
    });
    // Reset any leftover session from previous suite runs.
    await page.evaluate(() => window.localStorage.removeItem("vetdoc.chat.sessionId"));
    await page.reload();
    await expect(page.getByTestId("agent-health")).toBeVisible({ timeout: 15_000 });

    // ── Turn 1 ─────────────────────────────────────────────────────────
    await page
      .getByTestId("chat-input")
      .fill("Какие препараты для дегельминтизации собак?");
    await page.getByTestId("chat-send").click();

    const turn1 = page.getByTestId("chat-msg-assistant").last();
    await expect(turn1).toHaveAttribute("data-state", "complete", {
      timeout: 60_000,
    });

    // localStorage must now hold the server-issued session_id.
    const sid1 = await page.evaluate(() =>
      window.localStorage.getItem("vetdoc.chat.sessionId"),
    );
    expect(sid1).toMatch(/^[0-9a-f-]{36}$/);

    // ── Turn 2: bare "А какая дозировка?" ──────────────────────────────
    // On its own (Sprint 5 stream) this would refuse with reason=clarify.
    // Sprint 6 must allow the LLM to use turn-1 history.
    await page.getByTestId("chat-input").fill("А какая дозировка?");
    await page.getByTestId("chat-send").click();

    const turn2 = page.getByTestId("chat-msg-assistant").last();
    await expect(turn2).toHaveAttribute("data-state", "complete", {
      timeout: 60_000,
    });
    // Must not be a clarify refusal.
    expect(await turn2.getAttribute("data-state")).not.toBe("refused");

    // Session UUID stays the same — turn 2 reused the localStorage key.
    const sid2 = await page.evaluate(() =>
      window.localStorage.getItem("vetdoc.chat.sessionId"),
    );
    expect(sid2).toBe(sid1);

    // ── Refresh + turn 3: session survives reload ──────────────────────
    await page.reload();
    await expect(page.getByTestId("agent-health")).toBeVisible({ timeout: 15_000 });
    const sid3 = await page.evaluate(() =>
      window.localStorage.getItem("vetdoc.chat.sessionId"),
    );
    expect(sid3).toBe(sid1);

    await page.getByTestId("chat-input").fill("Расскажи подробнее");
    await page.getByTestId("chat-send").click();

    const turn3 = page.getByTestId("chat-msg-assistant").last();
    await expect(turn3).toHaveAttribute("data-state", "complete", {
      timeout: 60_000,
    });
    expect(await turn3.getAttribute("data-state")).not.toBe("refused");
  });

  test("Clear button resets the session UUID in localStorage", async ({ page }) => {
    await page.goto("/chat");
    await expect(page.getByTestId("agent-health")).toBeVisible({ timeout: 15_000 });

    // Seed a quick refusal so we have a message in the thread + a session_id.
    await page.evaluate(() => window.localStorage.removeItem("vetdoc.chat.sessionId"));
    await page.reload();
    await expect(page.getByTestId("agent-health")).toBeVisible({ timeout: 15_000 });

    await page.getByTestId("chat-input").fill("Какую дозу давать?");
    await page.getByTestId("chat-send").click();
    await expect(page.getByTestId("chat-msg-assistant").last()).toHaveAttribute(
      "data-state",
      "refused",
      { timeout: 15_000 },
    );

    const sidBefore = await page.evaluate(() =>
      window.localStorage.getItem("vetdoc.chat.sessionId"),
    );
    expect(sidBefore).toMatch(/^[0-9a-f-]{36}$/);

    await page.getByRole("button", { name: "Clear" }).click();
    const sidAfter = await page.evaluate(() =>
      window.localStorage.getItem("vetdoc.chat.sessionId"),
    );
    expect(sidAfter).toBeNull();
  });
});
