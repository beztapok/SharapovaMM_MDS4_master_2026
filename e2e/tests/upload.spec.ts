import { test, expect } from "@playwright/test";
import { resolve } from "node:path";

/**
 * Regression for the upload UX bug: the user picked a file but the Upload
 * button stayed disabled because the Title field was empty, with no inline
 * hint explaining why. Fix added:
 *   1. Title auto-fills from filename (sans .pdf) when the user picks a file
 *      and hasn't typed a title yet.
 *   2. A "*" marker on required fields.
 *   3. An inline hint next to the disabled button stating what's missing.
 *
 * These tests guard the contract so we don't regress this UX again.
 */

const PDF = resolve(__dirname, "../../test/vetdoc_test_amoxicillin.pdf");

test.describe("Upload UX", () => {
  test("Title auto-fills from filename when user picks file with empty title", async ({ page }) => {
    await page.goto("/documents");

    // Wait until React has hydrated by waiting for a known interactive element.
    const titleField = page.getByRole("textbox", { name: /title/i });
    await expect(titleField).toBeVisible();
    await expect(titleField).toHaveValue("");

    const fileInput = page.locator('input[type="file"]');
    await fileInput.setInputFiles(PDF);

    // After picking the file, title should be auto-populated.
    await expect(titleField).toHaveValue("vetdoc_test_amoxicillin");

    // And the Upload button must now be enabled.
    const uploadBtn = page.getByRole("button", { name: /^upload$/i });
    await expect(uploadBtn).toBeEnabled();
  });

  test("User-typed title is NOT overwritten by filename auto-fill", async ({ page }) => {
    await page.goto("/documents");
    const titleField = page.getByRole("textbox", { name: /title/i });
    await titleField.fill("My custom title");

    await page.locator('input[type="file"]').setInputFiles(PDF);

    // Auto-fill must respect existing user input.
    await expect(titleField).toHaveValue("My custom title");
  });

  test("Disabled Upload button shows the reason inline (no file → no title)", async ({ page }) => {
    await page.goto("/documents");

    const uploadBtn = page.getByRole("button", { name: /^upload$/i });
    await expect(uploadBtn).toBeDisabled();
    // Hint should explain *why*.
    await expect(page.getByText(/Choose a PDF file/i)).toBeVisible();

    // Type a title — still disabled because no file yet, hint changes.
    await page.getByRole("textbox", { name: /title/i }).fill("only a title");
    await expect(uploadBtn).toBeDisabled();
    await expect(page.getByText(/Choose a PDF file/i)).toBeVisible();
  });

  test("Required-field markers are visible (*) on Title and PDF file labels", async ({ page }) => {
    await page.goto("/documents");
    // Two required-field markers must exist near the labels.
    const stars = page.locator("label", { hasText: "*" });
    await expect(stars).toHaveCount(2);
  });
});
