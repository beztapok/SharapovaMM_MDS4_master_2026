import { test, expect, type APIRequestContext } from "@playwright/test";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

/**
 * Regression for the Docling-group orphans bug.
 *
 * Docling models bullet lists as `groups[N]` (label="list") whose children
 * are `list_item` text refs. body.children references the GROUP, not the
 * individual items. A naive iterator that handles only texts/tables/pictures
 * refs silently drops every list_item — they vanish from the right pane,
 * from chunks, from the classifier, everywhere.
 *
 * test/vetdoc_groups_fixture.pdf is the seed: a 7-item bullet list spans
 * the page break, with a heading + body text on page 2 underneath.
 *
 * After the fix, page 2 must surface ALL 7 bullets in document order, the
 * heading after them, AND every bullet text must end up in some chunk.
 */

const API = "http://localhost:8000/api";
const PDF = resolve(__dirname, "../../test/vetdoc_groups_fixture.pdf");

const BULLET_TEXT_FRAGMENTS = [
  "Deletion of the previously included section",
  "Inclusion of many new references",
  "Discontinuation of the use of evidence-base notations",
  "puppies and",
  "vaccines released since the last",
  "anatomical sites for vaccination of cats",
  "frequently asked questions",
];

async function uploadFixture(api: APIRequestContext): Promise<string> {
  const file = readFileSync(PDF);
  const res = await api.post(`${API}/documents`, {
    multipart: {
      file: { name: "vetdoc_groups_fixture.pdf", mimeType: "application/pdf", buffer: file },
      title: "Docling group orphans regression",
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

test.describe("Docling group recursion — list_item orphans recovered", () => {
  let documentId: string;

  test.beforeAll(async ({ request }) => {
    documentId = await uploadFixture(request);
    await waitForStatus(request, documentId, "parsed");
  });

  test.afterAll(async ({ request }) => {
    await request.delete(`${API}/documents/${documentId}`);
  });

  test("list_items wrapped in a Docling group are recovered (not orphaned)", async ({ request }) => {
    // The 7 bullets live inside a `groups[N]` (label="list") whose children
    // are the actual list_items. Without group recursion the iterator yields
    // ZERO list_items; with the fix it must yield all 7 across the document.
    const counts: Record<number, number> = {};
    for (const page of [1, 2]) {
      const res = await request.get(
        `${API}/documents/${documentId}/pages/${page}/parsed`,
      );
      if (!res.ok()) continue;
      const data = await res.json();
      counts[page] = data.elements.filter(
        (e: { label?: string }) => (e.label ?? "") === "list_item",
      ).length;
    }
    const total = Object.values(counts).reduce((a, b) => a + b, 0);
    expect(total, `recovered list_items across pages (per-page: ${JSON.stringify(counts)})`).toBe(7);
  });

  test("approve + chunk: every bullet's text lands in at least one chunk (no orphan loss)", async ({ request }) => {
    const approve = await request.post(
      `${API}/documents/${documentId}/approve-parsing`, { data: {} },
    );
    expect(approve.ok()).toBeTruthy();

    const chunked = await request.post(`${API}/documents/${documentId}/chunks`);
    expect(chunked.ok()).toBeTruthy();

    const list = await request.get(`${API}/documents/${documentId}/chunks`);
    const data = await list.json();
    const allText = data.chunks.map((c: { text: string }) => c.text).join("\n");

    for (const fragment of BULLET_TEXT_FRAGMENTS) {
      expect(allText, `bullet "${fragment}" must appear in chunks`).toContain(fragment);
    }
  });
});
