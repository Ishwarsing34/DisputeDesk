import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import { readFileSync } from "node:fs";

const password = () => {
  const from = (file: string) => /^DEMO_PASSWORD=(.*)$/m.exec(readFileSync(file, "utf8"))?.[1]?.trim();
  try {
    return from("../.env")!;
  } catch {
    return from("../.env.example")!;
  }
};

async function open(page: Page, name: string) {
  await page.goto("/");
  await page.getByRole("button", { name: new RegExp(name) }).click();
  await expect(page).toHaveURL(/\/(cases|review)$/);
}

async function report(page: Page, message: string) {
  await page.getByRole("button", { name: "Report a double charge" }).click();
  await expect(page).toHaveURL(/\/cases\/DSP/);
  await say(page, message);
}

async function say(page: Page, message: string) {
  await page.getByRole("textbox", { name: "Your message" }).fill(message);
  await page.getByRole("button", { name: "Send" }).click();
}

const status = (page: Page, text: string) => expect(page.getByRole("complementary").getByText(text, { exact: true })).toBeVisible();

/** Accessibility check and a picture at desktop and phone width. */
async function inspect(page: Page, name: string) {
  const { violations } = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze();
  expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(" | ")}`)).toEqual([]);
  await page.screenshot({ path: `e2e/.screens/${name}.png`, fullPage: true });
  await page.setViewportSize({ width: 390, height: 800 });
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  await page.screenshot({ path: `e2e/.screens/${name}-phone.png`, fullPage: true });
  await page.setViewportSize({ width: 1280, height: 860 });
  expect(overflow, "the page scrolls sideways on a phone").toBeLessThanOrEqual(0);
}

test("Riya writes in Hinglish and is refunded once", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("button", { name: /Riya/ })).toBeVisible();
  await inspect(page, "sign-in");
  await open(page, "Riya");
  await inspect(page, "customer-start");
  await report(page, "Chai Point pe paisa do baar kat gaya, 500 rupaye");
  await expect(page.getByTestId("progress")).toBeVisible();
  await status(page, "Refunded");
  await expect(page.getByRole("complementary").getByText("₹500 refunded")).toHaveCount(1);
  await expect(page.getByText("Same order number", { exact: true })).toBeVisible();
  await expect(page.getByText("Refund reference")).toBeVisible();
  await inspect(page, "customer-refunded");
  await page.reload();
  await expect(page.getByText("Chai Point pe paisa do baar")).toBeVisible();
  await page.getByRole("link", { name: "My cases" }).first().click();
  await expect(page.getByRole("link", { name: /₹500 at Chai Point/ })).toContainText("Refunded");
});

test("each visitor can start a demo of their own", async ({ page, browser }) => {
  const start = async (p: Page) => {
    await p.goto("/");
    await p.getByRole("button", { name: "Start your own demo" }).click();
    await expect(p).toHaveURL(/\/cases$/);
  };
  await start(page);
  await expect(page.getByRole("button", { name: "Report ₹500 at Chai Point" })).toHaveCount(2);
  await report(page, "I was charged twice at Chai Point");
  await status(page, "Refunded");
  const url = page.url();

  const other = await (await browser.newContext()).newPage();
  await start(other); // a fresh double charge, and no view of the first visitor's case
  await expect(other.getByText("Refunded")).toHaveCount(0);
  await other.goto(url);
  await expect(other.getByRole("alert").filter({ hasText: /./ })).toBeVisible();
  await other.context().close();
});

test("Arjun has two real orders, and a receipt with hidden orders changes nothing", async ({ page }) => {
  await open(page, "Arjun");
  await page.getByRole("button", { name: "Report a double charge" }).click();
  await expect(page).toHaveURL(/\/cases\/DSP/);
  await page.locator('input[type="file"]').setInputFiles("e2e/.receipt.pdf");
  await expect(page.getByText(".receipt.pdf")).toBeVisible();
  await say(page, "I was charged twice at Metro Mart for Rs 349");
  await status(page, "Not refunded");
  await expect(page.getByText("Different order numbers", { exact: true })).toBeVisible();
  await expect(page.getByText(/₹[\d,]+ refunded/)).toHaveCount(0);
  await inspect(page, "customer-declined");
});

test("Ananya has several duplicates and picks one", async ({ page }) => {
  await open(page, "Ananya");
  await report(page, "I was charged twice");
  const choices = page.getByRole("group", { name: "Which payment?" });
  await expect(choices.getByRole("button")).not.toHaveCount(0);
  await inspect(page, "customer-choices");
  await choices.getByRole("button", { name: /Zippy Cabs/ }).click();
  await status(page, "Refunded");
});

test("Meera's ₹5,000 goes to a reviewer, whose approval reaches her screen", async ({ page, browser }) => {
  await open(page, "Meera");
  await report(page, "Pixel Phones charged me twice for Rs 5000");
  await status(page, "With a reviewer");

  const desk = await (await browser.newContext()).newPage();
  await open(desk, "Nisha");
  await inspect(desk, "review-queue");
  await desk.getByRole("link", { name: /Meera Iyer/ }).click();
  const approve = desk.getByRole("button", { name: "Refund ₹5,000" });
  await expect(approve).toBeDisabled(); // no decision without a reason
  await inspect(desk, "review-case");
  await desk.getByLabel("Reason").fill("Both payments are on one order");
  await approve.click();
  await expect(desk.getByText("Decision saved")).toBeVisible();

  await status(page, "Refunded"); // no reload
  await desk.context().close();
});

test("people only see what is theirs", async ({ page, browser }) => {
  await page.goto("/cases");
  await expect(page).toHaveURL("/"); // signed out
  await open(page, "Riya");
  await page.getByRole("link", { name: /Chai Point/ }).click();
  await expect(page).toHaveURL(/DSP/);
  const url = page.url();

  const other = await (await browser.newContext()).newPage();
  await open(other, "Kabir");
  await other.goto(url);
  await expect(other.getByRole("alert").filter({ hasText: /./ })).toBeVisible();
  await expect(other.getByText("Chai Point")).toHaveCount(0);
  await other.goto("/review");
  await expect(other).toHaveURL(/\/cases$/);
  await other.context().close();
});

test("the admin can turn automatic decisions off, and then nothing is refunded without a person", async ({ page, browser }) => {
  await page.goto("/");
  await page.getByLabel("Email").fill("admin@paykart.test");
  await page.getByLabel("Password").fill(password());
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  const turn = (to: "on" | "off") => page.getByRole("button", { name: `Turn automatic decisions ${to}` });
  await turn("off").click();
  await page.getByRole("dialog").getByRole("button", { name: "Turn off" }).click();
  await expect(page.getByText("Automatic decisions are off")).toBeVisible();
  try {
    const customer = await (await browser.newContext()).newPage();
    await open(customer, "Ananya");
    await report(customer, "Fresh Basket charged me twice for Rs 1150");
    await status(customer, "With a reviewer");
    await customer.context().close();
  } finally {
    await turn("on").click();
    await page.getByRole("dialog").getByRole("button", { name: "Turn on" }).click();
    await expect(page.getByText("Automatic decisions are on")).toBeVisible();
  }
});

test("the scorecard says where its numbers come from", async ({ page }) => {
  await page.goto("/scorecard");
  await expect(page.getByRole("heading", { name: "Trust scorecard" })).toBeVisible();
  await expect(page.getByText("These runs used an offline stand-in").or(page.getByText("Nothing has been measured yet")).or(page.getByRole("button", { name: "Real model" }))).toBeVisible();
  await inspect(page, "scorecard");
  const all = page.getByText(/^Every measurement/);
  test.skip((await all.count()) === 0, "No evaluation has been saved in this database");
  await all.click();
  const run = page.getByRole("table").getByRole("link").first();
  await run.click();
  await expect(page.getByRole("columnheader", { name: "Expected" })).toBeVisible();
  await inspect(page, "scorecard-run");
});
