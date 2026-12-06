import { AxeBuilder } from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";

const ADMIN = "ki-e2e-admin";
const SESSION = "auto-fnd-e2e1";
const HEADLINE = "1 detection, and the picture is incomplete";
const INVESTIGATION = `/ui/investigations/${SESSION}`;

async function signIn(page: Page, key = ADMIN) {
  await page.goto("/ui/");
  await page.getByLabel("API key").fill(key);
  await page.getByLabel("API key").press("Enter");
  await expect(page.getByRole("heading", { level: 1, name: HEADLINE })).toBeVisible();
}

async function openInvestigation(page: Page) {
  await page.goto(INVESTIGATION);
  await expect(page.getByText("memory limit")).toBeVisible();
  await expect(page.getByText("checkout-7d9 0/1")).toBeVisible();
}

/** The three screens of stage 1, in the order a person meets them. */
async function walk(page: Page, check: (name: string) => Promise<void>) {
  await page.goto("/ui/");
  await expect(page.getByLabel("API key")).toBeVisible();
  await check("sign-in");
  await signIn(page);
  await check("now");
  await openInvestigation(page);
  await check("investigation");
}

test("a wrong key is refused; the admin key signs in using only the keyboard", async ({ page }) => {
  await page.goto("/ui/");
  await expect(page.getByLabel("API key")).toBeFocused();
  await page.keyboard.type("not-a-key");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("alert")).toHaveText("That key was not accepted.");
  await page.keyboard.press("Control+a");
  await page.keyboard.type(ADMIN);
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { level: 1, name: HEADLINE })).toBeVisible();
  await expect(page.getByText("Signed in as admin")).toBeVisible();
});

test("Now says what is incomplete and claims nothing about logs", async ({ page }) => {
  await signIn(page);
  const coverage = page.getByRole("complementary", { name: "What can be seen right now" });
  await expect(coverage.getByText("Not checked")).toBeVisible();
  await expect(coverage.getByText("Logs", { exact: true })).toBeVisible();
  // This server runs without the memory database: it must not be called working.
  await expect(coverage.getByText("Off (sqlite)")).toBeVisible();
});

test("a detection opens its investigation with evidence and the stored answer", async ({ page }) => {
  await signIn(page);
  await page.getByRole("link", { name: "Look up investigation" }).click();
  await expect(page).toHaveURL(INVESTIGATION);
  const evidence = page.getByRole("region", { name: "Evidence" });
  await expect(evidence.getByText("get pods -n shop")).toBeVisible();
  await expect(evidence.getByText("From this server's memory only: not a durable record")).toBeVisible();
  const conclusion = page.getByRole("region", { name: "Conclusion" });
  await expect(conclusion.getByText("memory limit")).toBeVisible();
  // The server removes the host of every address in a stored answer, so none of them is a link.
  await expect(conclusion.getByText("[image not loaded: address removed]")).toBeVisible();
  await expect(conclusion.getByText("the guide (address removed)", { exact: false })).toBeVisible();
  await expect(conclusion.getByRole("link")).toHaveCount(0);
});

test("an unknown session shows no evidence and does not claim there is none to find", async ({ page }) => {
  await signIn(page);
  await page.goto("/ui/investigations/no-such-session");
  const evidence = page.getByRole("region", { name: "Evidence" });
  await expect(evidence.getByText(/No record was found\.|Whether there is a record cannot be told\./)).toBeVisible();
  await expect(evidence.getByRole("listitem")).toHaveCount(0);
});

test("a read-only key signs in and reads", async ({ page }) => {
  await signIn(page, "ki-e2e-ro");
  await expect(page.getByText("Signed in as readonly")).toBeVisible();
  await openInvestigation(page);
});

test("no accessibility violations (WCAG 2.2 AA)", async ({ page }) => {
  await walk(page, async (name) => {
    const result = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]).analyze();
    expect(result.violations, name).toEqual([]);
  });
});

test("nothing is asked of another origin, nothing breaks the policy, the key is in no address", async ({ page, baseURL }) => {
  const addresses: string[] = [];
  const errors: string[] = [];
  page.on("request", (request) => addresses.push(request.url()));
  page.on("console", (message) => {
    // The browser logs every refused API call (401 before sign-in, 503 for the missing recorder).
    const refusedApiCall = message.text().startsWith("Failed to load resource") && message.location().url.includes("/v1/");
    if (message.type() === "error" && !refusedApiCall) errors.push(message.text());
  });
  page.on("pageerror", (error) => errors.push(error.message));
  await page.addInitScript(() => {
    document.addEventListener("securitypolicyviolation", (event) => console.error(`policy violation: ${event.violatedDirective} ${event.blockedURI}`));
  });
  await walk(page, async () => {});
  await page.getByRole("link", { name: "Now" }).click();
  await expect(page.getByRole("heading", { level: 1, name: HEADLINE })).toBeVisible();

  expect(errors).toEqual([]);
  expect(addresses.filter((a) => !a.startsWith("data:") && !a.startsWith(`${baseURL}/`))).toEqual([]);
  expect(addresses.filter((a) => a.includes(ADMIN))).toEqual([]);
});

test("a phone-width screen needs no sideways scrolling", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await walk(page, async (name) => {
    expect(await page.evaluate(() => document.documentElement.scrollWidth), name).toBeLessThanOrEqual(390);
  });
});

test("every button, input and navigation link is at least 44 px high", async ({ page }) => {
  await walk(page, async (name) => {
    const controls = page.locator("button, input, summary, nav a, a.button-quiet").filter({ visible: true });
    expect(await controls.count(), name).toBeGreaterThan(0);
    for (const control of await controls.all()) {
      const box = await control.boundingBox();
      expect(box?.height, `${name}: ${await control.evaluate((e) => e.outerHTML)}`).toBeGreaterThanOrEqual(44);
    }
  });
});

test("when a source stops answering, what was read stays and is marked old", async ({ page }) => {
  await page.clock.install();
  await signIn(page);
  await page.route("**/v1/findings**", (route) => route.fulfill({ status: 503, body: '{"detail":"stopped for the test"}' }));
  await page.clock.runFor(16_000);
  const detections = page.getByRole("region", { name: "Recent detections" });
  await expect(detections.getByText(/Could not refresh\. Showing what was read at/)).toBeVisible();
  await expect(detections.getByText("checkout-7d9", { exact: false }).first()).toBeVisible();
});
