import { test, expect, type APIRequestContext } from "@playwright/test";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

/**
 * E2E for the bug the user just reported:
 *   "Parsed content: table data appears as an inline string, not a rendered <table>;
 *    document structure is broken (table appears after warning instead of in place)."
 *
 * Strategy:
 *   1. Upload the test PDF via the API (skips the full UI upload path — that's
 *      its own test).
 *   2. Wait for parsing to finish.
 *   3. Open Parse Review for that document in the browser.
 *   4. Assert that the right pane contains a real <table> with the species column.
 *   5. Assert reading order — h1 heading appears before the <table>, which appears
 *      before the WARNING paragraph.
 */

const API = "http://localhost:8000/api";
const PDF = resolve(__dirname, "../../test/vetdoc_test_amoxicillin.pdf");

async function uploadFixture(api: APIRequestContext): Promise<string> {
  const file = readFileSync(PDF);
  const res = await api.post(`${API}/documents`, {
    multipart: {
      file: { name: "vetdoc_test_amoxicillin.pdf", mimeType: "application/pdf", buffer: file },
      title: "E2E table render test",
      language: "mixed",
    },
  });
  expect(res.ok()).toBeTruthy();
  const body = await res.json();
  return body.id as string;
}

async function waitForStatus(api: APIRequestContext, id: string, target: string, timeoutMs = 120_000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    const res = await api.get(`${API}/documents/${id}`);
    const body = await res.json();
    if (body.status === target) return body;
    if (body.status === "failed") throw new Error(`document ${id} failed: ${body.error}`);
    await new Promise((r) => setTimeout(r, 1500));
  }
  throw new Error(`timeout waiting for status=${target}`);
}

test.describe("Parse Review — table rendering", () => {
  let documentId: string;

  test.beforeAll(async ({ request }) => {
    documentId = await uploadFixture(request);
    await waitForStatus(request, documentId, "parsed");
  });

  test.afterAll(async ({ request }) => {
    await request.delete(`${API}/documents/${documentId}`);
  });

  test("right pane renders the dosage table as a real <table>, not inline text", async ({ page }) => {
    await page.goto(`/documents/${documentId}/parse-review?page=1`);

    // Elements is the default-active tab; switch to the rendered Markdown view.
    await page.getByTestId("tab-parsed-text").click();

    // The right pane Markdown view contains the rendered article.
    const article = page.locator("article").first();
    await expect(article).toBeVisible();

    // 1) A real <table> must exist (proof that remark-gfm parsed our Markdown).
    const table = article.locator("table").first();
    await expect(table).toBeVisible({ timeout: 15_000 });

    // 2) Header row must contain "Species", "Dose (mg/kg)", "Route".
    await expect(table.locator("thead, tr").first()).toContainText("Species");
    await expect(table).toContainText("Dose (mg/kg)");
    await expect(table).toContainText("Route");

    // 3) Body row for "Cat" with the canonical 10-20 dose.
    const catRow = table.locator("tr", { hasText: "Cat" }).first();
    await expect(catRow).toBeVisible();
    await expect(catRow).toContainText("10-20");
    await expect(catRow).toContainText("PO");
    await expect(catRow).toContainText("q12h");
  });

  test("reading order: heading → indications → table → source → warning", async ({ page }) => {
    await page.goto(`/documents/${documentId}/parse-review?page=1`);

    // Elements is the default-active tab; switch to the rendered Markdown view.
    await page.getByTestId("tab-parsed-text").click();

    const article = page.locator("article").first();
    await expect(article).toBeVisible();
    await expect(article.locator("table").first()).toBeVisible({ timeout: 15_000 });

    // Read all top-level block children of the article in DOM order.
    // We expect to see (a) at least one h1/h2/h3 with "Amoxicillin",
    // (b) an "Indications" paragraph, (c) the <table>, (d) "Source" paragraph,
    // (e) the WARNING paragraph — in this exact relative order.
    const blocks = await article.locator(":scope > *").all();
    const order: string[] = [];
    for (const el of blocks) {
      const tag = (await el.evaluate((n) => (n as Element).tagName)).toLowerCase();
      const text = ((await el.textContent()) ?? "").trim();
      if (!text) continue;
      if (/Amoxicillin\b/.test(text) && /^h[1-6]$/.test(tag)) order.push("HEADING");
      else if (/^Indications:/.test(text)) order.push("INDICATIONS");
      else if (tag === "table") order.push("TABLE");
      else if (/^Source:/.test(text)) order.push("SOURCE");
      else if (/^WARNING:/.test(text)) order.push("WARNING");
    }

    // We don't assert against exact string equality of the array (the parser may
    // emit stray short paragraphs), but the relative order matters.
    const idx = (label: string) => order.indexOf(label);
    expect(idx("HEADING"), "h1/h2 'Amoxicillin' present").toBeGreaterThanOrEqual(0);
    expect(idx("INDICATIONS"), "Indications paragraph present").toBeGreaterThan(idx("HEADING"));
    expect(idx("TABLE"), "table present").toBeGreaterThan(idx("INDICATIONS"));
    expect(idx("SOURCE"), "Source paragraph present").toBeGreaterThan(idx("TABLE"));
    expect(idx("WARNING"), "WARNING paragraph present").toBeGreaterThan(idx("SOURCE"));
  });

  test("left pane shows the rendered PNG of the original page", async ({ page }) => {
    await page.goto(`/documents/${documentId}/parse-review?page=1`);

    const img = page.locator(`img[alt="Page 1"]`);
    await expect(img).toBeVisible({ timeout: 15_000 });
    // Confirm the image actually loaded (naturalWidth > 0 means decoded bytes).
    const naturalWidth = await img.evaluate((el) => (el as HTMLImageElement).naturalWidth);
    expect(naturalWidth).toBeGreaterThan(100);
  });

  test("page 2 shows the table caption immediately above the rendered table", async ({ page }) => {
    // Regression for the caption-loss bug: Docling stores table captions
    // outside body.children (in table.captions[]), so a naive iterator drops
    // them. We resolve those refs and render the caption right before the
    // table. This test asserts both presence and relative DOM position.
    await page.goto(`/documents/${documentId}/parse-review?page=2`);

    // Elements is the default-active tab; switch to the rendered Markdown view.
    await page.getByTestId("tab-parsed-text").click();

    const article = page.locator("article").first();
    await expect(article).toBeVisible();
    await expect(article.locator("table").first()).toBeVisible({ timeout: 15_000 });

    const caption = article.getByText(/Table 5\.3\.2/);
    await expect(caption).toBeVisible();

    // Walk top-level children of <article> in DOM order; the caption text must
    // appear before the <table> element.
    const blocks = await article.locator(":scope > *").all();
    let captionIdx = -1;
    let tableIdx = -1;
    for (let i = 0; i < blocks.length; i++) {
      const tag = (await blocks[i].evaluate((n) => (n as Element).tagName)).toLowerCase();
      const text = ((await blocks[i].textContent()) ?? "").trim();
      if (tag === "table" && tableIdx === -1) tableIdx = i;
      if (/Table 5\.3\.2/.test(text) && captionIdx === -1 && tag !== "table") captionIdx = i;
    }
    expect(captionIdx, "caption present in article DOM").toBeGreaterThanOrEqual(0);
    expect(tableIdx, "table present in article DOM").toBeGreaterThanOrEqual(0);
    expect(captionIdx, "caption sits BEFORE the table").toBeLessThan(tableIdx);
  });
});
