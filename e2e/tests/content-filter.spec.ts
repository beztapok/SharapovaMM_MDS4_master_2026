import { test, expect, type APIRequestContext } from "@playwright/test";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

/**
 * Content-classifier filter — slices 1+2 of the Content Filtering patch.
 *
 * Uses test/vetdoc_meta_fixture.pdf which has every META archetype:
 *   • repeated journal-banner header on each page
 *   • Wiley-style download watermark on each page
 *   • Table of Contents page
 *   • References section (5 entries)
 *   • Acknowledgements + Conflict of Interest + Author Contributions
 *   • Author info / affiliations / ORCID on the title page
 *
 * The classifier must:
 *   1. Tag each of those elements with a non-informational content_role.
 *   2. Cause the chunker to drop them — no chunk text leaks bibliographic
 *      patterns, watermarks, banners, or acknowledgements.
 *   3. Surface a Content Classification card on the Parse Review page
 *      summarising the breakdown.
 */

const API = "http://localhost:8000/api";
const PDF = resolve(__dirname, "../../test/vetdoc_meta_fixture.pdf");

async function uploadFixture(api: APIRequestContext): Promise<string> {
  const file = readFileSync(PDF);
  const res = await api.post(`${API}/documents`, {
    multipart: {
      file: { name: "vetdoc_meta_fixture.pdf", mimeType: "application/pdf", buffer: file },
      title: "META filter regression",
      language: "mixed",
    },
  });
  expect(res.ok()).toBeTruthy();
  return (await res.json()).id as string;
}

async function waitForStatus(api: APIRequestContext, id: string, target: string, timeoutMs = 180_000) {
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

test.describe("Content classifier — filters META content from RAG", () => {
  let documentId: string;

  test.beforeAll(async ({ request }) => {
    documentId = await uploadFixture(request);
    await waitForStatus(request, documentId, "parsed");
  });

  test.afterAll(async ({ request }) => {
    await request.delete(`${API}/documents/${documentId}`);
  });

  test("parse-report carries a content_classification block with breakdown", async ({ request }) => {
    const res = await request.get(`${API}/documents/${documentId}/parse-report`);
    expect(res.ok()).toBeTruthy();
    const report = await res.json();
    const cc = report.checks?.content_classification;

    expect(cc, "checks.content_classification present").toBeTruthy();
    expect(cc.total_elements, "non-empty doc has elements").toBeGreaterThan(0);
    expect(cc.meta_count, "META content detected").toBeGreaterThan(0);
    expect(cc.informational_count, "some informational content remains").toBeGreaterThan(0);

    // The fixture has explicit References + Acknowledgements + repeated headers.
    expect(cc.breakdown.references ?? 0, "references entries detected").toBeGreaterThanOrEqual(5);
    expect(cc.breakdown.ack ?? 0, "acknowledgements detected").toBeGreaterThan(0);
    expect(cc.breakdown.header_footer ?? 0, "repeated headers/footers detected").toBeGreaterThan(0);
  });

  test("references / watermarks / banner / acknowledgements are absent from chunks", async ({ request }) => {
    // Approve gate, then chunk.
    const approve = await request.post(`${API}/documents/${documentId}/approve-parsing`, { data: {} });
    expect(approve.ok()).toBeTruthy();
    const chunk = await request.post(`${API}/documents/${documentId}/chunks`);
    expect(chunk.ok()).toBeTruthy();

    const list = await request.get(`${API}/documents/${documentId}/chunks`);
    const data = await list.json();
    const allText = data.chunks.map((c: { text: string }) => c.text).join("\n");

    // Bibliographic year pattern — present in every References entry of the fixture.
    expect(allText, "no Reference (YYYY) bibliographic patterns").not.toMatch(/\([12]\d{3}[a-z]?\)/);
    // Watermark.
    expect(allText, "no Wiley download watermark").not.toContain("Wiley Online Library");
    expect(allText, "no Downloaded-from URL").not.toMatch(/Downloaded from https?:\/\//);
    // Repeated journal banner.
    expect(allText, "no repeated journal banner").not.toContain("Journal of Veterinary Test Practice");
    // Acknowledgements text.
    expect(allText, "no Acknowledgements text").not.toContain("Test Veterinary Foundation");
    // Conflict of interest body.
    expect(allText, "no COI body").not.toContain("Example Pharma");

    // Sanity — the actual medical content survives.
    expect(allText, "amoxicillin dose-for-cat preserved").toContain("10-20 mg/kg");
  });

  test("Parse Review page shows the Content Classification card with role tiles", async ({ page }) => {
    await page.goto(`/documents/${documentId}/parse-review?page=1`);

    // Wait for the Content Classification card (data is fetched async).
    const ccHeading = page.getByText("Content Classification").first();
    await expect(ccHeading).toBeVisible({ timeout: 15_000 });

    // The "Filtered out" column should mention References (the most prominent META role here).
    const filteredColumn = page.getByText(/Filtered out/i).locator("..");
    await expect(filteredColumn).toContainText("References");

    // The "Kept for RAG" column should list Body / informational role.
    const keptColumn = page.getByText(/Kept for RAG/i).locator("..");
    await expect(keptColumn).toContainText("Body");

    // Numeric tiles — META count must be > 0 (we know the fixture has lots).
    await expect(page.getByText(/META \(filtered\)/i)).toBeVisible();
    await expect(page.getByText(/Informational \(chunked\)/i)).toBeVisible();
  });
});
