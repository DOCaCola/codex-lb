import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect, test, type Page, type Route } from "@playwright/test";

import {
  accounts,
  accountTrends,
  apiKeys,
  authSession,
  createRequestLogsResponse,
  filterOptions,
  models,
  overview,
  requestLogs,
  resetCreditSnapshots,
  settings,
  upstreamProxyAdmin,
  unauthenticatedSession,
} from "./fixtures";
import { createOpenRouterAccount } from "../src/features/openrouter/test-fixtures";
import { createClaudeAccount, createClaudeQuotaWindow } from "../src/features/claude/test-fixtures";
import { EMPTY_REPORT } from "../src/features/reports/test-fixtures";
import type { AnnouncementPhase, QuotaResetAnnouncement } from "../src/features/accounts/quota-reset-announcements";
import type { ClaudeAccount } from "../src/features/claude/api";
import type { WeeklyCreditPace } from "../src/features/dashboard/schemas";
import {
  createAccountSummary,
  createAccountTrends,
  createConversationDetails,
  createConversationEntry,
  createConversationsResponse,
  createModelContextWindowOverrides,
  createModelSource,
  createQuotaResetAnnouncement,
  createQuotaResetEvent,
  createQuotaResetFeeds,
  createRequestLogEntry,
} from "../src/test/mocks/factories";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SCREENSHOT_DIR = path.resolve(__dirname, "../../docs/screenshots");
const SCREENSHOT_PORT = process.env.SCREENSHOT_PORT ?? "4173";
const BASE_URL = process.env.SCREENSHOT_BASE_URL ?? `http://localhost:${SCREENSHOT_PORT}`;
const THEME_KEY = "codex-lb-theme";
const SETTLE_MS = 1500;

for (const theme of ["light", "dark"] as const) {
  test(`distinct plan tag colors — ${theme}`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width: 1920, height: 1800 });
    await applyTheme(page, theme);
    await interceptApi(page);
    await page.route("**/health/ready", route => fulfill(route, { status: "ok" }));
    const keys = [
      "free", "plus", "prolite", "pro", "team", "business", "enterprise", "edu",
      "max", "max_5x", "max_20x", "unknown",
      "guest", "go", "free_workspace", "education", "quorum", "k12",
    ];
    const requests = keys.map((planType, index) => createRequestLogEntry({
      id: index + 1, requestId: `plan-${planType}`, planType,
      modelSourceKind: planType.startsWith("max") || planType === "unknown" ? "claude" : null,
    }));
    await page.route("**/api/request-logs?*", route => fulfill(route, createRequestLogsResponse(requests, requests.length, false)));
    await page.goto(`${BASE_URL}/logs`);
    const table = page.getByRole("table").filter({ has: page.getByRole("columnheader", { name: "Plan", exact: true }) });
    await expect(table.locator("tbody tr")).toHaveCount(keys.length);
    const planColumn = await table.locator("thead th").allTextContents().then(headers => headers.indexOf("Plan"));
    expect(planColumn).toBeGreaterThanOrEqual(0);
    const badges = table.locator(`tbody td:nth-child(${planColumn + 1}) [data-slot=badge]`);
    await expect(badges).toHaveCount(keys.length);
    await table.screenshot({ path: testInfo.outputPath(`plan-tags-${theme}.png`), animations: "disabled" });

    const colors = await badges.evaluateAll(elements => elements.map(element => {
      const css = getComputedStyle(element);
      return [css.color, css.backgroundColor, css.borderColor];
    }));
    for (const channel of [0, 1, 2]) {
      expect(new Set(colors.map(color => color[channel])).size).toBe(keys.length);
    }

    // Use the browser's color parser to check both normal and hovered colors,
    // including color-mix(), rather than duplicating CSS theme resolution.
    for (let index = 0; index < keys.length; index++) {
      const badge = badges.nth(index);
      for (const hovered of [false, true]) {
        if (hovered) await badge.hover();
        const contrast = await badge.evaluate(element => {
          const canvas = document.createElement("canvas");
          canvas.width = canvas.height = 1;
          const context = canvas.getContext("2d")!;
          const luminance = (color: string) => {
            context.fillStyle = color;
            context.fillRect(0, 0, 1, 1);
            const rgb = [...context.getImageData(0, 0, 1, 1).data].slice(0, 3)
              .map(value => value / 255)
              .map(value => value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4);
            return rgb[0] * 0.2126 + rgb[1] * 0.7152 + rgb[2] * 0.0722;
          };
          const css = getComputedStyle(element);
          const foreground = luminance(css.color);
          const background = luminance(css.backgroundColor);
          return (Math.max(foreground, background) + 0.05) / (Math.min(foreground, background) + 0.05);
        });
        expect(contrast, `${keys[index]} ${theme} hovered=${hovered}`).toBeGreaterThanOrEqual(4.5);
      }
    }
  });

  test(`Claude gateway throughput — ${theme}`, async ({ page }, testInfo) => {
    const errors: string[] = [];
    page.on("pageerror", error => errors.push(error.message));
    await applyTheme(page, theme);
    await interceptApi(page);
    const requests = [
      createRequestLogEntry({
        requestId: "claude-burst", model: "anthropic/claude-opus-5-5", modelSourceKind: "claude",
        outputTokensRaw: 578, reasoningTokens: null, latencyMs: 6713, latencyFirstTokenMs: 6690,
      }),
      createRequestLogEntry({
        requestId: "claude-valid", model: "anthropic/claude-opus-5-5", modelSourceKind: "claude",
        outputTokensRaw: 100, reasoningTokens: 40, latencyMs: 2500, latencyFirstTokenMs: 500,
      }),
      createRequestLogEntry({
        requestId: "native-valid", model: "gpt-6-astra", modelSourceKind: null,
        outputTokensRaw: 200, reasoningTokens: 40, latencyMs: 1000, latencyFirstTokenMs: 200,
      }),
    ];
    await page.route("**/health/ready", route => fulfill(route, { status: "ok" }));
    await page.route("**/api/request-logs?*", route => fulfill(route, createRequestLogsResponse(requests, 3, false)));
    await page.goto(`${BASE_URL}/logs`);
    const table = page.getByRole("table").filter({ has: page.getByRole("columnheader", { name: /^TPS/ }) });
    const rows = table.locator("tbody tr");
    await expect(rows).toHaveCount(3);
    await expect(rows.nth(0).getByTitle(/Estimated output tokens/)).toHaveText("--");
    await expect(rows.nth(1).getByTitle(/Estimated output tokens/)).toHaveText("≈50.0");
    await expect(rows.nth(2).getByText("200.0", { exact: true })).toBeVisible();
    await table.screenshot({ path: testInfo.outputPath(`claude-throughput-${theme}.png`), animations: "disabled" });
    await rows.nth(0).getByRole("button", { name: "View Details", exact: true }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByTitle(/Estimated output tokens/)).toContainText("—");
    await expect(dialog.getByText("25130.4", { exact: true })).toHaveCount(0);
    await dialog.screenshot({ path: testInfo.outputPath(`claude-burst-detail-${theme}.png`), animations: "disabled" });
    expect(errors).toEqual([]);
  });
}

test("dashboard provider cards share sizing and anatomy", async ({
  page,
}, testInfo) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const native = [
    createAccountSummary({
      accountId: "native-alias",
      displayName: "Codex alias with email",
      email: "alias@example.com",
      availableResetCredits: 3,
    }),
    createAccountSummary({
      accountId: "native-plain",
      displayName: "plain@example.com",
      email: "plain@example.com",
    }),
    createAccountSummary({
      accountId: "native-actions",
      displayName: "Codex requiring recovery",
      status: "deactivated",
      availableResetCredits: 2,
    }),
  ];
  const openrouter = [
    createOpenRouterAccount({ id: "router-ready", name: "OpenRouter" }),
    createOpenRouterAccount({
      id: "router-stale",
      name: "OpenRouter stale balance",
    }),
  ];
  openrouter[1].state.key_error = "Monitoring failed";
  const claude = createClaudeAccount({
    id: "claude-two",
    name: "Claude quotas",
    expiresAt: "2026-10-01T12:00:00Z",
    quota: {
      observedAt: null,
      models: [],
      windows: [
        createClaudeQuotaWindow({ name: "five_hour", utilization: null, freshness: "unknown" }),
        createClaudeQuotaWindow({ name: "seven_day", utilization: 104, resetsAt: "2026-10-03T12:00:00Z", freshness: "stale" }),
      ],
    },
  });
  const claudeAccounts = [
    claude,
    {
      ...claude,
      id: "claude-weekly",
      name: "Claude weekly only",
      quota: { ...claude.quota, windows: [claude.quota.windows[1]] },
    },
  ];
  await interceptApi(page, authSession, native);
  await page.route("**/health/ready", (route) =>
    fulfill(route, { status: "ok" }),
  );
  await page.route("**/api/dashboard/overview**", (route) =>
    fulfill(route, { ...overview, accounts: native }),
  );
  await page.route("**/api/openrouter-accounts", (route) =>
    fulfill(route, { accounts: openrouter }),
  );
  await page.route("**/api/claude-accounts", (route) =>
    fulfill(route, { accounts: claudeAccounts }),
  );
  await page.emulateMedia({ reducedMotion: "reduce" });
  for (const theme of ["light", "dark"] as const) {
    await applyTheme(page, theme);
    await page.goto(BASE_URL);
    const grid = page.getByTestId("dashboard-account-cards");
    const cards = grid.getByTestId("dashboard-account-card");
    await expect(cards).toHaveCount(7);
    await expect(cards.filter({ hasText: "Claude weekly only" }).getByText(/^5h$/)).toHaveCount(0);
    await expect(cards.filter({ hasText: "Codex requiring recovery" }).getByTestId("account-card-strip")).toBeVisible();
    await expect(cards.filter({ hasText: "Codex alias with email" }).getByTestId("account-card-strip")).toHaveCount(0);
    for (const width of [1440, 768, 390, 320]) {
      await page.setViewportSize({ width, height: 1000 });
      const bounds = await cards.evaluateAll((elements) =>
        elements.map((card) => {
          const rect = card.getBoundingClientRect();
          const header = card.firstElementChild as HTMLElement;
          return {
            width: rect.width,
            headerHeight: header.getBoundingClientRect().height,
            contained: Array.from(card.querySelectorAll<HTMLElement>("span, button, a")).every((child) => {
              const r = child.getBoundingClientRect();
              return r.width === 0 || (r.left >= rect.left - 1 && r.right <= rect.right + 1 && r.top >= rect.top - 1 && r.bottom <= rect.bottom + 1);
            }),
          };
        }),
      );
      expect(bounds.every((card) => card.contained)).toBe(true);
      expect(Math.max(...bounds.map((card) => card.width)) - Math.min(...bounds.map((card) => card.width))).toBeLessThan(1);
      // Equal headers keep the limit rows of neighbouring cards on one line.
      expect(Math.max(...bounds.map((card) => card.headerHeight)) - Math.min(...bounds.map((card) => card.headerHeight))).toBeLessThan(1);
      await expect
        .poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth))
        .toBe(true);
      if (width === 1440)
        await grid.screenshot({
          path: testInfo.outputPath(`provider-cards-${theme}-desktop.png`),
          animations: "disabled",
          style: "header, footer { visibility: hidden !important; }",
        });
      if (width === 390)
        await cards.filter({ hasText: "Claude quotas" }).screenshot({
          path: testInfo.outputPath(`provider-cards-${theme}-mobile.png`),
          animations: "disabled",
          style: "header, footer { visibility: hidden !important; }",
        });
    }
  }
  expect(errors).toEqual([]);
});

test("dashboard quota section switches between Codex and Claude", async ({ page }, testInfo) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const hour = 3_600_000;
  const codexPace: WeeklyCreditPace = {
    unit: "credits",
    totalFullCredits: 201_600,
    totalActualRemainingCredits: 96_800,
    totalExpectedRemainingCredits: 115_200,
    actualUsedPercent: 52,
    scheduledUsedPercent: 43,
    deltaPercent: 9,
    scheduleGapCredits: 18_400,
    overPlanCredits: 18_400,
    projectedShortfallCredits: 0,
    pauseForBreakEvenHours: null,
    paceMultiplier: null,
    throttleToPercent: 82,
    reduceByPercent: null,
    proAccountEquivalentToCoverOverPlan: null,
    proAccountsToCoverOverPlan: null,
    projectedDepletionHours: 80,
    projectedMinimumRemainingCredits: 0,
    forecastBurnRateCreditsPerHour: 1_210,
    scheduledBurnRateCreditsPerHour: 1_200,
    status: "behind",
    accountCount: 4,
    staleAccountCount: 0,
    inactiveAccountCount: 0,
    confidence: "high",
    runwayStatus: "tight",
    headroomPercent: 48,
    headroomCredits: 96_800,
    burnRateRecentCreditsPerHour: 1_210,
    depletionEtaHours: 80,
    nextReliefInHours: 31,
    nextReliefCredits: 50_400,
    resetEvents: [
      { at: new Date(Date.now() + 31 * hour).toISOString(), creditsReturned: 50_400 },
      { at: new Date(Date.now() + 74 * hour).toISOString(), creditsReturned: 100_800 },
    ],
    saturatedAccountCount: 0,
    addProAccounts: null,
  };
  const claudePace: WeeklyCreditPace = {
    ...codexPace,
    unit: "pro_units",
    totalFullCredits: 11,
    totalActualRemainingCredits: 3.9,
    totalExpectedRemainingCredits: 5.5,
    scheduleGapCredits: 1.6,
    overPlanCredits: 1.6,
    projectedShortfallCredits: 1.3,
    status: "danger",
    accountCount: 3,
    runwayStatus: "runs_dry",
    headroomPercent: 35,
    headroomCredits: 3.9,
    burnRateRecentCreditsPerHour: 0.08,
    depletionEtaHours: 49,
    projectedDepletionHours: 49,
    forecastBurnRateCreditsPerHour: 0.08,
    scheduledBurnRateCreditsPerHour: 0.065,
    nextReliefInHours: 62,
    nextReliefCredits: 5,
    resetEvents: [{ at: new Date(Date.now() + 62 * hour).toISOString(), creditsReturned: 5 }],
    throttleToPercent: null,
    addProAccounts: 2,
  };
  const consumer = (name: string, requests: number, billableTokens: number, dominantModel: string, cost: number) => ({
    apiKeyId: `key_${name}`,
    name,
    requests,
    billableTokens,
    cachedTokens: Math.round(billableTokens * 0.6),
    dominantModel,
    costCoverage: { knownCostUsd: cost, pricedRequests: requests, unpricedRequests: 0, unmeteredRequests: 0, coverageUnknown: false },
    costBuckets: Array.from({ length: 12 }, (_, index) => Number(((cost / 12) * (0.5 + (index % 4) / 4)).toFixed(2))),
  });
  const claudeAccounts = [
    createClaudeAccount({
      id: "claude-pro",
      name: "DOCa Claude Pro",
      quota: {
        observedAt: null,
        models: [],
        windows: [
          createClaudeQuotaWindow({ name: "five_hour", utilization: 50 }),
          createClaudeQuotaWindow({ name: "seven_day", utilization: 72 }),
        ],
      },
    }),
    createClaudeAccount({
      id: "claude-max",
      name: "DOCa Claude",
      planType: "max",
      quotaWeights: { fiveHour: 5, weekly: 5 },
      quota: {
        observedAt: null,
        models: [],
        windows: [
          createClaudeQuotaWindow({ name: "five_hour", utilization: 20 }),
          createClaudeQuotaWindow({ name: "seven_day", utilization: 61 }),
        ],
      },
    }),
    createClaudeAccount({
      id: "claude-stale",
      name: "Claude Team",
      planType: "max",
      quotaWeights: { fiveHour: 5, weekly: 5 },
      quota: {
        observedAt: null,
        models: [],
        windows: [
          createClaudeQuotaWindow({ name: "five_hour", utilization: 10, freshness: "stale" }),
          createClaudeQuotaWindow({ name: "seven_day", utilization: 66 }),
        ],
      },
    }),
  ];
  await interceptApi(page);
  await page.route("**/health/ready", (route) => fulfill(route, { status: "ok" }));
  await page.route("**/api/dashboard/overview**", (route) =>
    fulfill(route, {
      ...overview,
      weeklyCreditPace: codexPace,
      claudeWeeklyPace: claudePace,
      topConsumers: {
        codex: [
          consumer("hermes-prod", 12_400, 9_800_000, "gpt-6.1-sol", 412.4),
          consumer("docacola-mac", 3_100, 4_200_000, "gpt-6-astra", 188.9),
          consumer("optec", 900, 1_100_000, "gpt-6.1-sol", 41.2),
        ],
        claude: [
          consumer("docacola-mac", 1_850, 6_300_000, "claude-opus-5-5", 96.7),
          consumer("hermes-prod", 240, 610_000, "claude-haiku-4-5", 1.9),
        ],
        antigravity: [],
      },
    }),
  );
  await page.route("**/api/claude-accounts", (route) => fulfill(route, { accounts: claudeAccounts }));
  await page.emulateMedia({ reducedMotion: "reduce" });
  for (const theme of ["light", "dark"] as const) {
    await applyTheme(page, theme);
    await page.goto(BASE_URL);
    const section = page.getByTestId("quota-section");
    const toggle = section.getByRole("group", { name: "Quota provider" });
    await toggle.getByRole("button", { name: "Codex" }).click();
    await expect(section).toHaveAttribute("data-provider", "codex");
    const activity = page.getByRole("heading", { name: "Activity" });
    const accountsGrid = page.getByTestId("dashboard-account-cards");
    expect((await activity.boundingBox())!.y).toBeGreaterThan((await accountsGrid.boundingBox())!.y);
    for (const provider of ["codex", "claude"] as const) {
      await toggle.getByRole("button", { name: provider === "codex" ? "Codex" : "Claude" }).click();
      await expect(section).toHaveAttribute("data-provider", provider);
      await expect(section.getByText(provider === "codex" ? "Remaining credits" : "Remaining quota")).toBeVisible();
      for (const width of [1440, 1024, 390] as const) {
        await page.setViewportSize({ width, height: 1000 });
        const grid = section.locator(".grid").first();
        const overflow = await grid.evaluate((element) =>
          Array.from(element.querySelectorAll<HTMLElement>("*")).some(
            (child) => child.getBoundingClientRect().right > element.getBoundingClientRect().right + 1,
          ),
        );
        expect(overflow).toBe(false);
        await page.waitForTimeout(SETTLE_MS);
        await section.screenshot({
          path: testInfo.outputPath(`quota-${provider}-${theme}-${width}.png`),
          animations: "disabled",
        });
      }
    }
  }
  expect(errors).toEqual([]);
});

test("dashboard Coming up lists capacity events", async ({ page }, testInfo) => {
  const hour = 3_600_000;
  const at = (hours: number) => new Date(Date.now() + hours * hour).toISOString();
  const pace = (overrides: Partial<WeeklyCreditPace>): WeeklyCreditPace => ({
    unit: "credits",
    totalFullCredits: 80_000,
    totalActualRemainingCredits: 25_600,
    totalExpectedRemainingCredits: 40_000,
    actualUsedPercent: 68,
    scheduledUsedPercent: 50,
    deltaPercent: 18,
    scheduleGapCredits: 14_400,
    overPlanCredits: 14_400,
    projectedShortfallCredits: 0,
    pauseForBreakEvenHours: null,
    paceMultiplier: null,
    throttleToPercent: null,
    reduceByPercent: null,
    proAccountEquivalentToCoverOverPlan: null,
    proAccountsToCoverOverPlan: null,
    projectedDepletionHours: null,
    projectedMinimumRemainingCredits: null,
    forecastBurnRateCreditsPerHour: null,
    scheduledBurnRateCreditsPerHour: 500,
    status: "on_track",
    accountCount: 3,
    staleAccountCount: 0,
    inactiveAccountCount: 0,
    confidence: "high",
    runwayStatus: "safe",
    ...overrides,
  });
  const codexAccounts = [
    createAccountSummary({
      accountId: "acc_plus_1", email: "plus1@example.com", alias: "Plus 1", displayName: "Plus 1", status: "rate_limited",
      usage: { primaryRemainingPercent: 70, secondaryRemainingPercent: 0, monthlyRemainingPercent: null },
      resetAtPrimary: at(2.5), resetAtSecondary: at(7.6),
    }),
    createAccountSummary({
      accountId: "acc_plus_2", email: "plus2@example.com", alias: "Plus 2", displayName: "Plus 2", status: "rate_limited",
      usage: { primaryRemainingPercent: 0, secondaryRemainingPercent: 30, monthlyRemainingPercent: null },
      resetAtPrimary: at(3.2), resetAtSecondary: at(52),
    }),
    createAccountSummary({
      accountId: "acc_pro", email: "pro@example.com", alias: "Pro", displayName: "Pro", planType: "pro",
      usage: { primaryRemainingPercent: 14, secondaryRemainingPercent: 64, monthlyRemainingPercent: null },
      resetAtPrimary: at(1.4), resetAtSecondary: at(100),
    }),
  ];
  const claudeAccounts = [
    createClaudeAccount({
      id: "claude-max",
      name: "DOCa Claude",
      planType: "max",
      quota: {
        observedAt: null,
        models: [],
        windows: [
          createClaudeQuotaWindow({ name: "five_hour", utilization: 98, resetsAt: at(0.4) }),
          createClaudeQuotaWindow({ name: "seven_day", utilization: 90, resetsAt: at(9.75) }),
        ],
      },
    }),
  ];
  await interceptApi(page, authSession, codexAccounts);
  await page.route("**/health/ready", (route) => fulfill(route, { status: "ok" }));
  await page.route("**/api/account-subscriptions", (route) =>
    fulfill(route, { ends: [{ accountId: "acc_pro", modelSourceId: null, endsAt: at(70) }] }),
  );
  await page.route("**/api/dashboard/overview**", (route) =>
    fulfill(route, {
      ...overview,
      accounts: codexAccounts,
      weeklyCreditPace: pace({
        resetEvents: [
          { at: at(7.6), creditsReturned: 36_800 },
          { at: at(52), creditsReturned: 5_300 },
          { at: at(100), creditsReturned: 18_100 },
        ],
        subscriptionEnds: [{ at: at(70), weeklyCredits: 50_400 }],
      }),
      claudeWeeklyPace: pace({
        unit: "pro_units",
        totalFullCredits: 1,
        accountCount: 1,
        runwayStatus: "runs_dry",
        depletionEtaHours: 5,
        resetEvents: [{ at: at(9.75), creditsReturned: 0.9 }],
      }),
    }),
  );
  await page.route("**/api/claude-accounts**", (route) => fulfill(route, { accounts: claudeAccounts }));
  await page.emulateMedia({ reducedMotion: "reduce" });
  for (const theme of ["light", "dark"] as const) {
    await applyTheme(page, theme);
    await page.goto(BASE_URL);
    const section = page.getByTestId("upcoming-section");
    const horizon = section.getByRole("group", { name: "Coming up horizon" });
    await horizon.getByRole("button", { name: "24h" }).click();
    await expect(section.getByTestId("upcoming-event")).toHaveCount(6);
    await expect(section.getByTestId("upcoming-event").filter({ hasText: "Plus 1" })).toContainText("back · Weekly resets");
    await section.screenshot({ path: testInfo.outputPath(`coming-up-24h-${theme}.png`), animations: "disabled" });
    await horizon.getByRole("button", { name: "7d" }).click();
    await expect(section.getByTestId("upcoming-event").filter({ hasText: "subscription ends" })).toHaveCount(1);
    await section.screenshot({ path: testInfo.outputPath(`coming-up-7d-${theme}.png`), animations: "disabled" });
  }

  // An announced reset in each of its states: its Coming up row and the chip on the pace card.
  const postUrl = "https://x.com/thsottiaux/status/2134162240869916889";
  const post = (
    provider: QuotaResetAnnouncement["sources"][number]["provider"],
    role: QuotaResetAnnouncement["sources"][number]["role"],
  ): QuotaResetAnnouncement["sources"][number] => ({
    provider,
    role,
    postId: "2134162240869916889",
    postUrl,
    postedAt: at(-0.5),
    firstSeenAt: at(-0.49),
    expectedAt: null,
    expired: false,
  });
  const observed = (accountId: string) => ({ accountId, window: "secondary", windowMinutes: 10_080, observedAt: at(-0.2) });
  const details = { comment: "Limits reset for everyone", url: postUrl };
  const phases: Record<AnnouncementPhase, Partial<QuotaResetAnnouncement>> = {
    open: { resetsAt: null, sources: [post("tokenusage", "sighting")] },
    upcoming: { ...details, resetsAt: at(6), sources: [post("tokenusage", "sighting"), post("codexreset", "detail")] },
    overdue: { ...details, resetsAt: at(-1), sources: [post("nextreset", "announcement")] },
    rolling: { ...details, resetsAt: at(-0.3), accountsReset: 1, observations: [observed("acc_plus_1")] },
    confirmed: {
      ...details,
      resetsAt: at(-0.3),
      confirmedAt: at(-0.1),
      accountsReset: 2,
      observations: [observed("acc_plus_1"), observed("acc_plus_2")],
      sources: [post("nextreset", "confirmation")],
    },
  };
  let announcement = createQuotaResetAnnouncement();
  await page.route("**/api/quota-reset-announcements", (route) => fulfill(route, { announcements: [announcement] }));
  await page.route("**/api/dashboard/overview**", (route) =>
    fulfill(route, {
      ...overview,
      accounts: codexAccounts,
      weeklyCreditPace: pace({
        headroomPercent: 20,
        headroomCredits: 16_000,
        burnRateRecentCreditsPerHour: 400,
        depletionEtaHours: 64,
        nextReliefInHours: 7.6,
        nextReliefCredits: 36_800,
        resetEvents: [
          { at: at(7.6), creditsReturned: 36_800 },
          { at: at(52), creditsReturned: 5_300 },
          { at: at(100), creditsReturned: 18_100 },
        ],
      }),
    }),
  );
  await applyTheme(page, "light");
  for (const [phase, overrides] of Object.entries(phases)) {
    announcement = createQuotaResetAnnouncement({ announcedAt: at(-0.5), openUntil: at(24), ...overrides });
    await page.goto(BASE_URL);
    const section = page.getByTestId("upcoming-section");
    await expect(section.getByTestId("upcoming-event").and(page.locator("[data-announced]"))).toHaveAttribute("data-announced", phase);
    await expect(page.getByTestId("weekly-pace-announcement")).toHaveAttribute("data-announced", phase);
    await section.screenshot({ path: testInfo.outputPath(`announced-${phase}-coming-up.png`), animations: "disabled" });
    await page.screenshot({ path: testInfo.outputPath(`announced-${phase}-dashboard.png`), fullPage: true, animations: "disabled" });
    await section.getByRole("button", { name: "Edit announced reset" }).first().click();
    await page.getByRole("dialog").screenshot({ path: testInfo.outputPath(`announced-${phase}-dialog.png`), animations: "disabled" });
  }
});

test("reset history on the account page and the tracker settings", async ({ page }, testInfo) => {
  const ago = (hours: number) => new Date(Date.now() - hours * 3_600_000).toISOString();
  const announcement = createQuotaResetAnnouncement({
    id: "announcement-1",
    resetsAt: ago(42),
    announcedAt: ago(48),
    confirmedAt: ago(41.3),
    openUntil: ago(17.3),
    state: "closed",
  });
  const announced = { kind: "announced", announcementId: announcement.id, comment: "Limits reset for everyone", url: "https://x.com/thsottiaux/status/2134162240869916889" } as const;
  const fiveHour = { window: "primary", windowMinutes: 300 } as const;
  const events = [
    createQuotaResetEvent({ id: "refill-2", ...fiveHour, usedPercentBefore: 64, observedAt: ago(5) }),
    createQuotaResetEvent({ id: "redeemed", kind: "redeemed", usedPercentBefore: 88, observedAt: ago(20) }),
    createQuotaResetEvent({ id: "announced-5h", ...announced, ...fiveHour, usedPercentBefore: 41, observedAt: ago(41.795) }),
    createQuotaResetEvent({ id: "announced-week", ...announced, usedPercentBefore: 73, observedAt: ago(41.8) }),
    createQuotaResetEvent({ id: "surprise", kind: "unexpected", usedPercentBefore: 52, observedAt: ago(104.5) }),
    createQuotaResetEvent({ id: "refill-1", ...fiveHour, usedPercentBefore: 97, observedAt: ago(122) }),
    createQuotaResetEvent({ id: "weekly", observedAt: ago(144) }),
  ].map((event) => ({ ...event, accountId: "acc_01" }));
  const trend = (remaining: (hoursAgo: number) => number) =>
    Array.from({ length: 28 }, (_, index) => ({ t: ago((28 - index) * 6), v: remaining((28 - index) * 6) }));
  // The weekly limit drains from each of its resets above, the 5h limit over its own window.
  const weeklyResets = [20, 41.8, 104.5, 144, 168];
  const trends = createAccountTrends("acc_01", {
    primary: trend((hoursAgo) => 100 - (hoursAgo % 5) * 12),
    secondary: trend((hoursAgo) => Math.max(0, 100 - (weeklyResets.find((reset) => reset >= hoursAgo)! - hoursAgo) * 1.4)),
  });
  const feeds = createQuotaResetFeeds().map((feed) => ({
    ...feed,
    checkedAt: new Date().toISOString(),
    succeededAt: new Date(Date.now() - (feed.provider === "nextreset" ? 540_000 : 20_000)).toISOString(),
    error: feed.provider === "nextreset" ? "HTTP 503" : null,
  }));
  await interceptApi(page);
  await page.route("**/health/ready", (route) => fulfill(route, { status: "ok" }));
  await page.route("**/api/quota-reset-announcements", (route) => fulfill(route, { announcements: [announcement] }));
  await page.route("**/api/quota-reset-events**", (route) => fulfill(route, { events }));
  await page.route("**/api/accounts/acc_01/trends", (route) => fulfill(route, trends));
  await page.route("**/api/settings/quota-reset-feeds", (route) => fulfill(route, { feeds }));
  await page.emulateMedia({ reducedMotion: "reduce" });
  for (const theme of ["light", "dark"] as const) {
    await applyTheme(page, theme);
    await page.goto(`${BASE_URL}/providers/acc_01`);
    const history = page.getByTestId("reset-history");
    await expect(history.getByTestId("reset-history-row")).toHaveCount(4);
    await expect(page.getByTestId("reset-marker-legend")).toHaveCount(4);
    // Short settle for the Recharts SVG of the trend.
    await page.waitForTimeout(SETTLE_MS);
    await history.screenshot({ path: testInfo.outputPath(`reset-history-${theme}.png`), animations: "disabled" });
    await page.screenshot({ path: testInfo.outputPath(`reset-history-page-${theme}.png`), fullPage: true, animations: "disabled" });
    await history.getByRole("button", { name: "All" }).click();
    await expect(history.getByTestId("reset-history-row")).toHaveCount(6);

    await page.goto(`${BASE_URL}/settings/notifications`);
    const trackers = page.getByTestId("reset-feed-settings");
    await expect(trackers.getByTestId("reset-feed")).toHaveCount(3);
    await trackers.screenshot({ path: testInfo.outputPath(`reset-feeds-${theme}.png`), animations: "disabled" });
  }
});

test("Codex and OpenRouter shared model controls", async ({ page }, testInfo) => {
  const browserErrors: string[] = [];
  page.on("pageerror", (error) => browserErrors.push(error.message));
  const native = { ...accounts[0], alias: "Codex Research" };
  let nativeModels = {
    allModels: true, selectedModels: ["gpt-6-astra"], reasoningRestrictions: {},
    catalog: [
      { model: "gpt-6-astra", displayName: "GPT-6 Astra", contextWindow: 272000, supportsTools: true, supportsVision: true, supportsReasoning: true, available: true, reasoningLevels: ["none", "low", "medium", "high", "max"], defaultReasoningLevel: "medium" },
      { model: "gpt-6-sol", displayName: "GPT-6 Sol", contextWindow: 272000, supportsTools: true, supportsVision: true, supportsReasoning: true, available: true, reasoningLevels: ["low", "medium", "high", "max"], defaultReasoningLevel: "low" },
    ],
  };
  const provider = createOpenRouterAccount({ name: "OpenRouter Research" });
  provider.state.catalog = [{ id: "vendor/coder", name: "Coder", context_length: 1000000, image: null,
    pricing: { prompt: 0.0000005, input_cache_read: 0.00000005, completion: 0.000002 }, supported_parameters: ["tools", "reasoning"],
    architecture: { input_modalities: ["text", "image"], output_modalities: ["text"] },
    top_provider: { context_length: 1000000, max_completion_tokens: 64000 }, reasoning: null }];
  provider.state.selections = [{ model: "vendor/coder", contextWindow: 262144, maxOutputTokens: null, displayName: null }];
  await interceptApi(page, authSession, [native]);
  await page.route("**/health/ready", route => fulfill(route, { status: "ok" }));
  await page.route(`**/api/accounts/${native.accountId}/models`, async (route) => {
    if (route.request().method() === "PUT") nativeModels = { ...nativeModels, ...route.request().postDataJSON() };
    return fulfill(route, nativeModels);
  });
  await page.route("**/api/openrouter-accounts**", async (route) => {
    const pathname = new URL(route.request().url()).pathname;
    if (pathname.endsWith("/trends")) return fulfill(route, { series: [{ key: "requests", label: "Requests", colorIndex: 0, dashed: false,
      points: [{ t: "2026-09-29T10:00:00Z", v: 5 }, { t: "2026-09-29T11:00:00Z", v: 10 }] }] });
    if (route.request().method() === "PATCH") {
      const body = route.request().postDataJSON();
      if (body.allModels !== undefined) provider.state.all_models = body.allModels;
      if (body.routingPolicy !== undefined) provider.routingPolicy = body.routingPolicy;
      if (body.selections !== undefined) provider.state.selections = body.selections;
      if (body.reasoningRestrictions !== undefined) provider.state.reasoning_restrictions = body.reasoningRestrictions;
      return fulfill(route, provider);
    }
    return fulfill(route, { accounts: [provider] });
  });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await applyTheme(page, "light");
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 900 });
    for (const [id, label, expectedAll] of [[native.accountId, "codex", true], [provider.id, "openrouter", false]] as const) {
      await page.goto(`${BASE_URL}/providers/${id}`);
      await expect(page.getByRole("switch", { name: /All models/ })).toHaveCount(0);
      if (label === "openrouter") {
        const curve = page.locator('[aria-label="OpenRouter activity"] .recharts-area-curve');
        await expect(curve).toHaveCount(1);
        expect(await curve.getAttribute("d")).not.toContain("NaN");
      } else {
        await expect(page.locator(".recharts-area-curve").first()).toBeVisible();
        for (const curve of await page.locator(".recharts-area-curve").all()) {
          expect(await curve.getAttribute("d")).not.toContain("NaN");
        }
      }
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
      await page.screenshot({ path: testInfo.outputPath(`${label}-detail-${width}.png`), fullPage: true, animations: "disabled" });
      await page.getByRole("button", { name: "Settings", exact: true }).click();
      await expect(page).toHaveURL(new RegExp(`/providers/${id}/settings$`));
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
      await page.screenshot({ path: testInfo.outputPath(`${label}-settings-${width}.png`), fullPage: true, animations: "disabled" });
      await page.getByRole("button", { name: label === "codex" ? "Models (All)" : "Models (1)", exact: true }).click();
      await expect(page.getByRole("dialog")).toBeVisible();
      await expect(page.getByRole("switch", { name: /All models/ })).toBeChecked({ checked: expectedAll });
      await page.screenshot({ path: testInfo.outputPath(`${label}-models-${width}.png`), animations: "disabled" });
      await page.getByRole("button", { name: "Cancel", exact: true }).click();
    }
  }
  await page.goto(`${BASE_URL}/providers/${native.accountId}/settings`);
  await page.getByRole("button", { name: "Models (All)", exact: true }).click();
  await page.getByRole("switch", { name: /All models/ }).click();
  await page.getByRole("button", { name: "Save 1 model", exact: true }).click();
  await expect(page.getByRole("button", { name: "Models (1)", exact: true })).toBeVisible();
  expect(nativeModels.selectedModels).toEqual(["gpt-6-astra"]);
  await page.getByRole("button", { name: "Models (1)", exact: true }).click();
  await page.getByRole("switch", { name: /All models/ }).click();
  await page.getByRole("button", { name: "Save 1 model", exact: true }).click();
  await expect(page.getByRole("button", { name: "Models (All)", exact: true })).toBeVisible();
  expect(browserErrors).toEqual([]);
});

test("Claude automatic models and shared account presentation", async ({ page }, testInfo) => {
  const browserErrors: string[] = [];
  page.on("pageerror", (error) => browserErrors.push(error.message));
  const account: ClaudeAccount = createClaudeAccount({
    planType: "pro",
    id: "claude-preview", name: "Claude Research", isEnabled: true,
    maxConcurrency: null, routingPolicy: "burn_first", credentialStatus: "ready",
    expiresAt: "2026-10-01T12:00:00Z",
    state: {
      subscription: null, subscription_updated_at: null, subscription_error: null,
      all_models: false,
      reasoning_restrictions: {},
      selections: [{ model: "claude-opus-5" }],
      catalog: [
        { id: "claude-opus-5", display_name: "Claude Opus 5", max_input_tokens: 1000000, max_tokens: 128000, reasoning_levels: ["low", "medium", "high", "max"], default_reasoning_level: "high" },
        { id: "claude-haiku-4-5", display_name: "Claude Haiku 4.5", max_input_tokens: 200000, max_tokens: 64000, reasoning_levels: ["low", "medium", "high", "max"], default_reasoning_level: "medium" },
        { id: "unknown", display_name: "Model awaiting metadata", max_input_tokens: null, max_tokens: null, reasoning_levels: [], default_reasoning_level: null },
      ],
      catalog_updated_at: "2026-09-29T08:00:00Z", catalog_error: null,
      usage_updated_at: "2026-09-29T08:00:00Z", usage_error: null,
    },
    quota: { observedAt: "2026-09-29T08:00:00Z", models: [], windows: [
      { name: "five_hour", utilization: 24, resetsAt: "2026-09-29T13:00:00Z", freshness: "fresh", exhausted: false },
      { name: "seven_day", utilization: 62, resetsAt: "2026-10-03T12:00:00Z", freshness: "stale", exhausted: false },
    ] },
  });
  await interceptApi(page, authSession, accounts.slice(0, 1));
  await page.route("**/api/dashboard/overview**", route => fulfill(route, { ...overview, accounts: accounts.slice(0, 1) }));
  await page.route("**/health/ready", route => fulfill(route, { status: "ok" }));
  await page.route("**/api/claude-accounts**", (route) => {
    const p = new URL(route.request().url()).pathname;
    if (p === "/api/claude-accounts") return fulfill(route, { accounts: [account] });
    if (p === "/api/claude-accounts/claude-preview/refresh" && route.request().method() === "POST") {
      account.planType = "ultra";
      account.state.subscription = {
        subscription_type: "claude_max", rate_limit_tier: "default_claude_max_20x",
        source: "bootstrap", observed_at: "2026-10-01T12:00:00Z",
      };
      account.state.subscription_updated_at = "2026-10-01T12:00:00Z";
      return fulfill(route, account);
    }
    if (p.endsWith("/version")) return fulfill(route, {
      effectiveVersion: "2.1.283", discoveredVersion: "2.1.283", pinnedVersion: null,
      lastCheckedAt: null, lastChangedAt: null, error: null,
    });
    if (p.endsWith("/trends")) return fulfill(route, { series: [
      { key: "five_hour", label: "5-hour", points: [
        { t: "2026-09-29T08:00:00Z", v: 92 }, { t: "2026-09-29T09:00:00Z", v: 76 },
        { t: "2026-09-29T10:00:00Z", v: null }, { t: "2026-09-29T11:00:00Z", v: 68 }, { t: "2026-09-29T12:00:00Z", v: 60 },
      ], dashed: false, colorIndex: 0 },
      { key: "seven_day", label: "Weekly", points: [
        { t: "2026-09-29T08:00:00Z", v: 54 }, { t: "2026-09-29T09:00:00Z", v: 50 },
        { t: "2026-09-29T10:00:00Z", v: null }, { t: "2026-09-29T11:00:00Z", v: 42 }, { t: "2026-09-29T12:00:00Z", v: 38 },
      ], dashed: false, colorIndex: 1 },
      { key: "weekly_plan", label: "Weekly plan", dashed: true, colorIndex: 1, points: [
        { t: "2026-09-29T08:30:00Z", v: 76.19 }, { t: "2026-09-29T12:00:00Z", v: 61.90 },
      ] },
    ] });
    return route.abort();
  });
  await applyTheme(page, "light");
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto(`${BASE_URL}/providers/claude-preview`);
  const detail = page.getByTestId("claude-account-detail");
  await expect(detail.getByText("Pro", { exact: true })).toBeVisible();
  await detail.getByRole("button", { name: "Check limits", exact: true }).click();
  await expect(detail.getByText("Ultra", { exact: true })).toBeVisible();
  await expect(page.getByTestId("provider-rail").getByText("Ultra", { exact: true })).toBeVisible();
  await expect(page.getByRole("switch", { name: /All models/ })).toHaveCount(0);
  await expect(page.locator('[aria-label="Claude quota history"] .recharts-surface')).toBeVisible();
  await expect(page.getByText("Weekly plan", { exact: true })).toBeVisible();
  await expect(page.getByText(/Weekly Opus/)).toHaveCount(0);
  const curves = page.locator('[aria-label="Claude quota history"] .recharts-area-curve');
  await expect(curves).toHaveCount(2);
  for (const curve of await curves.all()) {
    expect((await curve.getAttribute("d"))!.match(/M/g)).toHaveLength(2);
    expect(await curve.getAttribute("d")).not.toContain("NaN");
  }
  await page.screenshot({ path: testInfo.outputPath("claude-detail-desktop.png"), fullPage: true, animations: "disabled" });
  await detail.getByRole("button", { name: "Settings", exact: true }).click();
  await expect(page.getByRole("combobox", { name: "Routing policy" })).toBeVisible();
  await expect(detail.getByRole("region", { name: "Claude Code version" })).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath("claude-settings-desktop.png"), fullPage: true, animations: "disabled" });
  await page.setViewportSize({ width: 390, height: 844 });
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: testInfo.outputPath("claude-detail-mobile.png"), fullPage: true, animations: "disabled" });
  await page.getByRole("button", { name: "Models (1)", exact: true }).click();
  await expect(page.getByRole("switch", { name: /All models/ })).not.toBeChecked();
  await expect(page.getByText(/1M context.*128K maximum output.*64K default output/i)).toBeVisible();
  await expect(page.getByRole("checkbox", { name: "Model awaiting metadata — Unavailable" })).toBeDisabled();
  await page.screenshot({ path: testInfo.outputPath("claude-models-mobile.png"), animations: "disabled" });
  await page.getByRole("button", { name: "Cancel", exact: true }).click();
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.getByRole("button", { name: "Models (1)", exact: true }).click();
  await page.screenshot({ path: testInfo.outputPath("claude-models-desktop.png"), animations: "disabled" });
  await page.getByRole("button", { name: "Cancel", exact: true }).click();
  await page.goto(BASE_URL);
  const claudeCard = page.locator('[data-testid="dashboard-account-card"][data-provider="claude"]');
  await expect(claudeCard).toBeVisible();
  await expect(claudeCard.locator(".plan-badge")).toHaveText("Ultra");
  await claudeCard.scrollIntoViewIfNeeded();
  await claudeCard.screenshot({ path: testInfo.outputPath("claude-dashboard.png"), animations: "disabled" });
  await page.getByRole("radio", { name: /List/i }).click();
  const rows = page.getByTestId("dashboard-account-list");
  await expect(rows.getByText("Claude Research")).toBeVisible();
  await expect(rows.getByText("Ultra", { exact: true })).toBeVisible();
  await rows.screenshot({ path: testInfo.outputPath("claude-dashboard-list.png"), animations: "disabled" });
  expect(browserErrors).toEqual([]);
});

// CSS injected before page load to skip all animations/transitions instantly.
const DISABLE_ANIMATIONS_CSS = `
*, *::before, *::after {
  animation-duration: 0s !important;
  animation-delay: 0s !important;
  transition-duration: 0s !important;
  transition-delay: 0s !important;
}
`;

type Theme = "light" | "dark";
type SessionOverride = typeof authSession | typeof unauthenticatedSession;

test("API comparison trends across metrics and modes on desktop and mobile", async ({ page }, testInfo) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await interceptApi(page);
  await page.route("**/health/ready", (route) => fulfill(route, { status: "ok" }));
  const names = ["Production", "Development", "Research", "Automation", "Mobile", "Test", "Unpriced provider"];
  const keys = names.map((name, index) => ({ ...apiKeys[index % apiKeys.length], id: `compare-${index}`, name }));
  let trendRequests = 0;
  await page.route("**/api/api-keys/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/api-keys/") return fulfill(route, keys);
    if (path !== "/api/api-keys/trends") return route.fallback();
    trendRequests++;
    return fulfill(route, {
      since: "2026-09-23T00:00:00Z", until: "2026-09-30T00:00:00Z",
      series: keys.map((key, index) => {
        const points = Array.from({ length: 168 }, (_, hour) => {
          const date = new Date(Date.UTC(2026, 8, 23, hour));
          const activity = Math.max(0, Math.sin((hour + index * 3) / 4)) * (1 + hour / 168);
          return { t: date.toISOString(), v: index === 6 ? 0 : Number((activity * (7 - index) / 8).toFixed(4)),
            pricedRequests: index === 6 ? 0 : 5, unpricedRequests: index === 6 ? 5 : 0,
            unmeteredRequests: 0, coverageUnknown: false };
        });
        return { keyId: key.id, name: key.name, isDeleted: false, cost: points,
          tokens: points.map((point, hour) => ({ ...point, v: Math.round((index + 1) * (1 + Math.sin(hour / 4)) * 1800) })) };
      }),
    });
  });
  await applyTheme(page, "light");
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto(BASE_URL);
  await page.getByRole("link", { name: "API Keys", exact: true }).click();
  const panel = page.getByTestId("api-keys-comparison-trend");
  await expect(panel.getByRole("heading", { name: "Usage Trend by API Key (7d)" })).toBeVisible();
  await expect(panel.locator(".recharts-area-curve")).toHaveCount(6);
  const legend = panel.getByRole("group", { name: "Visible API keys" });
  await expect(legend.getByRole("button", { name: "Other", exact: true })).toBeVisible();
  await expect(legend.getByRole("button", { name: "Production", exact: true })).toBeVisible();
  await panel.locator("..").screenshot({ path: testInfo.outputPath("api-trends-overview-desktop.png"), animations: "disabled" });
  const plot = panel.locator(".recharts-surface");
  const bounds = (await plot.boundingBox())!;
  await plot.hover({ position: { x: bounds.width * 0.7, y: bounds.height * 0.5 } });
  await expect(panel.locator('[role="tooltip"]')).toContainText("Some costs are unknown; displayed amounts include recorded costs only.");
  await page.mouse.move(0, 0);
  await panel.getByRole("button", { name: "Cumulative", exact: true }).click();
  await expect(panel.locator(".recharts-line-curve")).toHaveCount(6);
  for (const curve of await panel.locator(".recharts-line-curve").all()) {
    expect(await curve.getAttribute("d")).not.toContain("NaN");
  }
  await panel.screenshot({ path: testInfo.outputPath("api-trends-cumulative-cost.png"), animations: "disabled" });
  await panel.getByRole("button", { name: "Tokens", exact: true }).click();
  await expect(legend.getByRole("button", { name: "Unpriced provider", exact: true })).toBeVisible();
  await expect(legend.getByRole("button", { name: "Production", exact: true })).toHaveCount(0);
  await legend.getByRole("button", { name: "Research", exact: true }).click();
  await expect(panel.locator(".recharts-line-curve")).toHaveCount(5);
  await panel.getByRole("button", { name: "Per hour", exact: true }).click();
  await expect(panel.locator(".recharts-area-curve")).toHaveCount(5);
  await expect(legend.getByRole("button", { name: "Research", exact: true })).toHaveAttribute("aria-pressed", "false");
  await legend.getByRole("button", { name: "Research", exact: true }).click();
  await expect(panel.locator(".recharts-area-curve")).toHaveCount(6);
  await page.setViewportSize({ width: 390, height: 844 });
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await panel.evaluate((element) => element.scrollIntoView({ block: "center", behavior: "instant" }));
  await panel.screenshot({ path: testInfo.outputPath("api-trends-hourly-tokens-mobile.png"), animations: "disabled" });
  await panel.getByRole("button", { name: "Cost", exact: true }).click();
  await panel.getByRole("button", { name: "Cumulative", exact: true }).click();
  await panel.evaluate((element) => element.scrollIntoView({ block: "center", behavior: "instant" }));
  await panel.screenshot({ path: testInfo.outputPath("api-trends-cumulative-cost-mobile.png"), animations: "disabled" });
  expect(trendRequests).toBe(1);
  expect(errors).toEqual([]);
});

test("API key table lifetime share and key page on desktop and mobile", async ({ page }, testInfo) => {
  await interceptApi(page);
  const keys = [{
    ...apiKeys[0],
    usageSummary: {
      requestCount: 426943, totalTokens: 80000, cachedInputTokens: 12000,
      totalCostUsd: 44248.05, pricedRequests: 422859, unpricedRequests: 99,
      unmeteredRequests: 3985, coverageUnknown: false,
    },
  }, {
    ...apiKeys[1],
    usageSummary: {
      requestCount: 10000, totalTokens: 40000, cachedInputTokens: 6000,
      totalCostUsd: 14749.35, pricedRequests: 10000, unpricedRequests: 0,
      unmeteredRequests: 0, coverageUnknown: false,
    },
  }];
  await page.route("**/api/api-keys/**", (route) => {
    if (new URL(route.request().url()).pathname !== "/api/api-keys/") return route.fallback();
    return fulfill(route, keys);
  });
  for (const theme of ["light", "dark"] as const) {
    await applyTheme(page, theme);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(BASE_URL + "/keys");
    const list = page.getByTestId("api-keys-list");
    const rows = list.getByTestId("api-key-row");
    await expect(rows).toHaveCount(2);
    await expect(rows.filter({ hasText: keys[0].name })).toContainText("75%");
    await expect(rows.filter({ hasText: keys[1].name })).toContainText("25%");
    await expect(list).not.toContainText(/known|incomplete|priced|unmetered/);
    for (const [name, width, height] of [["desktop", 1440, 900], ["mobile", 390, 844]] as const) {
      await page.setViewportSize({ width, height });
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
      await list.screenshot({ path: testInfo.outputPath("api-keys-table-" + theme + "-" + name + ".png"), animations: "disabled" });
    }

    await page.setViewportSize({ width: 1440, height: 900 });
    await rows.filter({ hasText: keys[0].name }).getByRole("link", { name: keys[0].name }).click();
    await expect(page.getByRole("heading", { name: keys[0].name })).toBeVisible();
    await expect(page.getByTestId("api-key-rail")).toBeVisible();
    await page.screenshot({ path: testInfo.outputPath("api-key-overview-" + theme + ".png"), fullPage: true, animations: "disabled" });

    await page.getByRole("group", { name: "Key view" }).getByRole("button", { name: /settings/i }).click();
    await page.getByLabel("Name").fill(keys[0].name + " renamed");
    const saveBar = page.getByRole("region", { name: "Unsaved changes" });
    await expect(saveBar).toBeVisible();
    const statusBar = page.locator("footer").last();
    for (const [name, width, height] of [["desktop", 1440, 900], ["mobile", 390, 844]] as const) {
      await page.setViewportSize({ width, height });
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
      // The sticky save bar stays above the status bar, which wraps to several lines on phones.
      await expect.poll(async () => {
        const bar = (await saveBar.boundingBox())!;
        return bar.y + bar.height <= (await statusBar.boundingBox())!.y;
      }).toBe(true);
      await page.screenshot({ path: testInfo.outputPath("api-key-settings-" + theme + "-" + name + ".png"), animations: "disabled" });
    }
  }
});

// ── Route interception ──

function fulfill(route: Route, data: unknown) {
  return route.fulfill({
    contentType: "application/json",
    body: JSON.stringify(data),
  });
}

async function interceptApi(
  page: Page,
  session: SessionOverride = authSession,
  accountList = accounts,
) {
  await page.route("**/api/**", (route) => {
    const url = new URL(route.request().url());
    const p = url.pathname;

    if (p === "/api/dashboard-auth/session") return fulfill(route, session);
    if (p === "/api/dashboard/overview") return fulfill(route, overview);
    if (p === "/api/request-logs/options") return fulfill(route, filterOptions);
    if (p === "/api/request-logs") {
      const limit = Math.max(1, Number(url.searchParams.get("limit") ?? 50));
      const offset = Math.max(0, Number(url.searchParams.get("offset") ?? 0));
      const slice = requestLogs.slice(offset, offset + limit);
      return fulfill(route, createRequestLogsResponse(slice, requestLogs.length, offset + limit < requestLogs.length));
    }
    if (p === "/api/conversations") {
      return fulfill(
        route,
        createConversationsResponse([createConversationEntry({ conversationId: "conv_abc" })], 1, false),
      );
    }
    if (p === "/api/conversations/conv_abc") {
      return fulfill(route, createConversationDetails({ conversationId: "conv_abc" }));
    }
    if (p === "/api/accounts") return fulfill(route, { accounts: accountList });
    if (p === "/api/openrouter-accounts") return fulfill(route, { accounts: [] });
    if (p === "/api/claude-accounts") return fulfill(route, { accounts: [] });
    if (p === "/api/antigravity-accounts") return fulfill(route, { accounts: [] });
    if (p === "/api/model-sources/") return fulfill(route, { sources: [] });
    if (p === "/api/reports") return fulfill(route, EMPTY_REPORT);
    const trendsMatch = p.match(/^\/api\/accounts\/([^/]+)\/trends$/);
    if (trendsMatch) {
      const trends = accountTrends[trendsMatch[1]];
      if (trends) return fulfill(route, trends);
      return route.fulfill({ status: 404, contentType: "application/json", body: JSON.stringify({ error: { code: "account_not_found", message: "Account not found" } }) });
    }
    if (p === "/api/settings") return fulfill(route, settings);
    if (p === "/api/settings/upstream-proxy") return fulfill(route, upstreamProxyAdmin);
    const usageResetCreditsMatch = p.match(/^\/api\/accounts\/([^/]+)\/usage-reset-credits$/);
    if (usageResetCreditsMatch) {
      const accountId = decodeURIComponent(usageResetCreditsMatch[1]);
      const snapshot = resetCreditSnapshots[accountId];
      return fulfill(route, {
        accountId,
        rateLimitResetCredits: { availableCount: snapshot?.availableCount ?? 0 },
      });
    }
    const resetCreditsMatch = p.match(/^\/api\/accounts\/([^/]+)\/rate-limit-reset-credits$/);
    if (resetCreditsMatch) {
      return fulfill(route, resetCreditSnapshots[decodeURIComponent(resetCreditsMatch[1])] ?? null);
    }
    if (p === "/api/models") return fulfill(route, { models });
    if (p === "/api/api-keys" || p === "/api/api-keys/") return fulfill(route, apiKeys);
    if (p === "/api/api-keys/trends") return fulfill(route, { since: "2026-09-23T00:00:00Z", until: "2026-09-30T00:00:00Z", series: [] });

    return route.abort();
  });

  await page.route("**/health", (route) => fulfill(route, { status: "ok" }));
}

// ── Theme ──

async function applyTheme(page: Page, theme: Theme) {
  await page.addInitScript(
    ({ key, value }: { key: string; value: string }) => {
      window.localStorage.setItem(key, value);
    },
    { key: THEME_KEY, value: theme },
  );
}

// ── Capture helper ──

async function capture(
  page: Page,
  opts: {
    file: string;
    theme: Theme;
    route: string;
    fullPage?: boolean;
    session?: SessionOverride;
    waitFor?: string;
    beforeScreenshot?: (page: Page) => Promise<void>;
  },
) {
  await applyTheme(page, opts.theme);
  await interceptApi(page, opts.session);

  // Trigger prefers-reduced-motion so the existing CSS media query kicks in.
  await page.emulateMedia({ reducedMotion: "reduce" });
  // Inject blanket CSS before page scripts run to kill CSS animations instantly.
  // (addInitScript survives navigation; addStyleTag on about:blank does not.)
  await page.addInitScript((css: string) => {
    const style = document.createElement("style");
    style.textContent = css;
    (document.head ?? document.documentElement).appendChild(style);
  }, DISABLE_ANIMATIONS_CSS);

  await page.goto(`${BASE_URL}${opts.route}`, { waitUntil: "networkidle" });

  if (opts.waitFor) {
    await page.waitForSelector(opts.waitFor, { timeout: 10_000 });
  }

  // Short settle for JS-driven rendering (Recharts SVG mutations etc.)
  await page.waitForTimeout(SETTLE_MS);

  if (opts.beforeScreenshot) {
    await opts.beforeScreenshot(page);
  }

  // For fullPage captures, un-fix the sticky footer so it flows at the document bottom
  // instead of floating at the original viewport boundary.
  if (opts.fullPage) {
    await page.evaluate(() => {
      const footer = document.querySelector("footer");
      if (footer) footer.style.position = "relative";
      // Remove the bottom padding that was reserving space for the fixed footer
      const layout = document.querySelector("main")?.parentElement;
      if (layout) layout.style.paddingBottom = "0";
    });
  }

  await page.screenshot({
    path: path.join(SCREENSHOT_DIR, opts.file),
    type: "jpeg",
    quality: 90,
    fullPage: opts.fullPage ?? false,
  });
}

// ── Scenes ──

test("dashboard — light", async ({ page }) => {
  await capture(page, { file: "dashboard.jpg", theme: "light", route: "/dashboard" });
});

test("dashboard — dark", async ({ page }) => {
  await capture(page, { file: "dashboard-dark.jpg", theme: "dark", route: "/dashboard" });
});

test("logs conversations — desktop", async ({ page }) => {
  await capture(page, {
    file: "dashboard-conversations.jpg",
    theme: "light",
    route: "/logs?view=conversations",
    waitFor: '[data-slot="table"]',
  });
});

test("logs conversations — narrow", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await capture(page, {
    file: "dashboard-conversations-narrow.jpg",
    theme: "light",
    route: "/logs?view=conversations",
    waitFor: '[data-slot="table"]',
  });
});

test("provider observability details", async ({ page }, testInfo) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await interceptApi(page);
  const details = createConversationDetails({ conversationId: "conv_abc", start: "2026-09-24T10:00:00Z", latest: "2026-10-01T10:00:00Z" });
  await page.route("**/health/ready", (route) => fulfill(route, { status: "ok" }));
  details.analytics = {
    start: "2026-09-24T10:00:00.001Z", end: "2026-10-01T10:00:00.001Z",
    activity: [
      { at: "2026-09-30T10:00:00Z", requests: 12, errors: 1, cancelled: 2 },
      { at: "2026-10-01T10:00:00Z", requests: 3, errors: 0, cancelled: 0 },
    ],
    models: details.modelStats.map((stat) => ({
      model: stat.modelEffort.model, reasoningEffort: stat.modelEffort.reasoningEffort,
      requests: 15, errors: 1, cancelled: 2, meanTtftMs: 1234,
      ttftSamples: 11, meanTps: 45.6, tpsSamples: 8,
      cacheWriteTokens: 2000, cacheWriteSamples: 12,
    })),
  };
  await page.route("**/api/conversations/conv_abc", (route) => fulfill(route, details));
  for (const theme of ["light", "dark"] as const) {
    await applyTheme(page, theme);
    await page.goto(`${BASE_URL}/logs?view=conversations`);
    await page.getByRole("button", { name: /view details/i }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByText("45.6 tok/s").first()).toBeVisible();
    await expect(dialog.locator(".recharts-surface")).toBeVisible();
    await dialog.screenshot({ path: testInfo.outputPath(`conversation-analytics-${theme}.png`) });
  }
  expect(errors).toEqual([]);
});

test("logs conversation details dialog", async ({ page }) => {
  await capture(page, {
    file: "dashboard-conversation-details.jpg",
    theme: "light",
    route: "/logs?view=conversations",
    waitFor: '[data-slot="table"]',
    beforeScreenshot: async (currentPage) => {
      await currentPage.getByRole("button", { name: /view details/i }).click();
      await currentPage.getByRole("dialog").waitFor();
      await currentPage.getByTestId("conversation-details-information").waitFor();
    },
  });
});

test("accounts — light", async ({ page }) => {
  await capture(page, { file: "accounts.jpg", theme: "light", route: "/providers" });
});

test("accounts — dark", async ({ page }) => {
  await capture(page, { file: "accounts-dark.jpg", theme: "dark", route: "/providers" });
});

test("provider rail keeps many accounts in an internal scroll region", async ({ page }) => {
  const manyAccounts = Array.from({ length: 40 }, (_, index) =>
    createAccountSummary({
      accountId: `acc_overflow_${index}`,
      email: `overflow-${index}@example.com`,
      displayName: `Overflow Account ${index}`,
      planType: "plus",
      status: "active",
    }),
  );

  await applyTheme(page, "light");
  await interceptApi(page, authSession, manyAccounts);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.addInitScript((css: string) => {
    const style = document.createElement("style");
    style.textContent = css;
    (document.head ?? document.documentElement).appendChild(style);
  }, DISABLE_ANIMATIONS_CSS);
  await page.setViewportSize({ width: 1440, height: 1200 });
  await page.goto(`${BASE_URL}/providers/acc_overflow_0`, { waitUntil: "networkidle" });

  const rail = page.getByTestId("provider-rail");
  await expect(rail.getByRole("link", { name: "All providers" })).toBeVisible();
  const railList = page.getByTestId("provider-rail-scroll");
  const dimensions = await railList.evaluate((element) => ({
    clientHeight: element.clientHeight,
    scrollHeight: element.scrollHeight,
  }));
  expect(dimensions.scrollHeight).toBeGreaterThan(dimensions.clientHeight);
  const railBox = await rail.boundingBox();
  const statusBarBox = await page.locator("footer").boundingBox();
  if (!railBox || !statusBarBox) {
    throw new Error("Provider rail or status bar is not measurable");
  }
  expect(railBox.y + railBox.height).toBeLessThanOrEqual(statusBarBox.y - 8);

  await page.goto(`${BASE_URL}/providers`, { waitUntil: "networkidle" });
  await expect(page.getByTestId("provider-account-row")).toHaveCount(40);
  await expect(page.getByRole("button", { name: "Add account" })).toBeVisible();
});

test("settings — light", async ({ page }) => {
  await capture(page, { file: "settings.jpg", theme: "light", route: "/settings/routing", fullPage: true });
});

for (const width of [1440, 390]) {
  test(`model source editor — ${width}`, async ({ page }) => {
    await page.setViewportSize({ width, height: 1000 });
    await applyTheme(page, "light");
    await interceptApi(page);
    const source = createModelSource({ name: "Model gateway" });
    source.models[0] = { ...source.models[0], displayName: null, inputPer1M: 0.5, cachedInputPer1M: 0.1, outputPer1M: 1.5 };
    source.models.push({ ...source.models[0], id: 2, model: "free-model", inputPer1M: 0, outputPer1M: 0 });
    await page.route("**/api/model-sources/", (route) => fulfill(route, { sources: [source] }));
    await page.goto(`${BASE_URL}/settings/models`);
    await page.getByRole("button", { name: "Edit Model gateway" }).click();
    await expect(page.getByRole("dialog")).toBeVisible();
    await expect(page.getByRole("dialog").getByRole("button", { name: "Save", exact: true })).toBeVisible();
    const dialog = page.getByRole("dialog");
    const box = await dialog.boundingBox();
    expect(box!.width).toBeLessThanOrEqual(width);
    await page.screenshot({ animations: "disabled", path: path.join(SCREENSHOT_DIR, `model-source-editor-${width}.png`) });
    await page.getByTestId("model-source-edit-scroll-region").evaluate((element) => { element.scrollTop = element.scrollHeight; });
    await page.screenshot({ animations: "disabled", path: path.join(SCREENSHOT_DIR, `model-source-editor-${width}-bottom.png`) });
  });
}

for (const theme of ["light", "dark"] as const) {
  test(`model catalogue names — ${theme}`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width: 1440, height: 1400 });
    await applyTheme(page, theme);
    await interceptApi(page);
    const catalogue = createModelContextWindowOverrides();
    catalogue.models.push(
      {
        ...catalogue.models[2]!,
        slug: "openrouter/z-ai/glm-5.3-flash",
        displayName: "GLM 5.3 Flash",
        providerDisplayName: "Z.ai: GLM 5.3 Flash",
        renamed: true,
        provider: "openrouter",
        defaultContextWindow: 256000,
        maxContextWindow: 256000,
      },
      {
        ...catalogue.models[2]!,
        slug: "openai-apikey/gpt-image-2.6-sunburst",
        displayName: "gpt-image-2.6-sunburst",
        providerDisplayName: "gpt-image-2.6-sunburst",
        image: true,
        provider: "openai_apikey",
        defaultContextWindow: null,
        maxContextWindow: null,
        defaultPredictionMode: null,
      },
    );
    await page.route("**/api/settings/model-context-window-overrides", (route) => fulfill(route, catalogue));
    await page.goto(`${BASE_URL}/settings/models`);
    const section = page.locator("#model-catalogue");
    await expect(section.getByText("openrouter/z-ai/glm-5.3-flash")).toBeVisible();
    await section.screenshot({ path: testInfo.outputPath(`model-catalogue-${theme}.png`), animations: "disabled" });
    await section.getByRole("button", { name: "Edit gpt-5.4" }).click();
    await expect(section.getByLabel("Name for gpt-5.4")).toBeFocused();
    await section.screenshot({ path: testInfo.outputPath(`model-catalogue-editor-${theme}.png`), animations: "disabled" });
  });
}

for (const width of [1440, 390]) {
  test(`request conversation details link — ${width}`, async ({ page }, testInfo) => {
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.setViewportSize({ width, height: 1000 });
    await applyTheme(page, "light");
    await interceptApi(page);
    const request = { ...requestLogs[0], conversationId: "conv_abc" };
    await page.route("**/health/ready", (route) => fulfill(route, { status: "ok" }));
    await page.route("**/api/request-logs?*", (route) =>
      fulfill(route, createRequestLogsResponse([request], 1, false)),
    );
    let detailsFetches = 0;
    await page.route("**/api/conversations/conv_abc", (route) => {
      detailsFetches += 1;
      return fulfill(route, createConversationDetails({ conversationId: "conv_abc" }));
    });
    await page.goto(`${BASE_URL}/logs`);
    await page.getByRole("button", { name: "View Details", exact: true }).click();
    const requestDialog = page.getByRole("dialog");
    const action = requestDialog.getByRole("button", { name: "View details for conversation conv_abc" });
    await expect(action).toBeVisible();
    expect(detailsFetches).toBe(0);
    await action.scrollIntoViewIfNeeded();
    await requestDialog.screenshot({ animations: "disabled", path: testInfo.outputPath("request-conversation-link.png") });
    const originalUrl = page.url();
    await action.focus();
    await page.keyboard.press("Enter");
    const detailsDialog = page.getByRole("dialog");
    await expect(detailsDialog.getByRole("heading", { name: "Conversation Details", exact: true })).toBeVisible();
    await expect(detailsDialog.getByTestId("conversation-details-information")).toBeVisible();
    await expect(detailsDialog.getByText("conv_abc", { exact: true })).toBeVisible();
    await expect(page.getByRole("dialog")).toHaveCount(1);
    expect(detailsFetches).toBe(1);
    expect(page.url()).toBe(originalUrl);
    await detailsDialog.screenshot({ animations: "disabled", path: testInfo.outputPath("request-conversation-details.png") });
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(page.getByRole("button", { name: "View Details", exact: true })).toBeVisible();
    expect(errors).toEqual([]);
  });
}

test("provider request attribution", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  await applyTheme(page, "light");
  await interceptApi(page);
  const request = { ...requestLogs[0], accountId: null, modelSourceId: "src-demo", modelSourceKind: "openrouter", modelSourceName: "OpenRouter personal", model: "openrouter/qwen/qwen3.8-27b:free", status: "error", errorCode: "429", errorMessage: "Provider returned error" };
  await page.route("**/api/request-logs?*", route => fulfill(route, createRequestLogsResponse([request], 1, false)));
  await page.route("**/api/request-logs/options*", route => fulfill(route, { ...filterOptions, accountIds: ["source:src-demo"], accountLabels: { "source:src-demo": "OpenRouter personal" } }));
  await page.goto(`${BASE_URL}/logs`);
  await expect(page.getByRole("cell", { name: "OpenRouter personal", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "View Details" }).click();
  await expect(page.getByRole("dialog").getByText("OpenRouter personal", { exact: true })).toBeVisible();
  await page.getByRole("dialog").screenshot({ animations: "disabled", path: test.info().outputPath("provider-request-details.png") });
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "Accounts", exact: true }).click();
  await expect(page.getByRole("menuitemcheckbox", { name: "OpenRouter personal" })).toBeVisible();
  const filtered = page.waitForRequest(request => new URL(request.url()).pathname === "/api/request-logs" && new URL(request.url()).searchParams.get("accountId") === "source:src-demo");
  await page.getByRole("menuitemcheckbox", { name: "OpenRouter personal" }).click();
  await filtered;
});

for (const width of [1440, 390]) {
  test(`provider routing pools — ${width}`, async ({ page }) => {
    await page.setViewportSize({ width, height: 1000 });
    await applyTheme(page, "light");
    await interceptApi(page);
    await page.route("**/api/settings", route => fulfill(route, {
      ...settings, routingStrategy: "single_account", singleAccountId: accounts[0].accountId,
      claudeSingleAccountId: "claude-routing",
    }));
    await page.route("**/api/claude-accounts", route => fulfill(route, { accounts: [{
      id: "claude-routing", name: "Claude research", isEnabled: true, credentialStatus: "ready",
      planType: "pro",
      maxConcurrency: null, expiresAt: "2026-10-01T12:00:00Z",
      state: { subscription: null, subscription_updated_at: null, subscription_error: null, all_models: false, selections: [], catalog: [], catalog_updated_at: null, catalog_error: null, usage_updated_at: null, usage_error: null },
      quota: { observedAt: null, windows: [], models: [] },
    }] }));
    await page.goto(`${BASE_URL}/settings/routing`);
    const claude = page.getByRole("combobox", { name: "Selected Claude account" });
    await expect(claude).toHaveText("Claude research");
    await claude.scrollIntoViewIfNeeded();
    const openai = page.getByRole("combobox", { name: "Selected OpenAI account" });
    await expect(openai).toBeVisible();
    expect((await claude.boundingBox())!.width).toBeLessThan(width);
    await page.screenshot({ animations: "disabled", path: test.info().outputPath(`routing-pools-${width}.png`) });
  });
}

test("settings — dark", async ({ page }) => {
  await capture(page, { file: "settings-dark.jpg", theme: "dark", route: "/settings/routing", fullPage: true });
});

for (const width of [1440, 390]) {
  test(`claude unified accounts — ${width}`, async ({ page }) => {
    await page.setViewportSize({ width, height: 1000 });
    await applyTheme(page, "light");
    await interceptApi(page);
    const account = createClaudeAccount({
      id: "src_claude_demo", name: "Research Claude", isEnabled: true, maxConcurrency: null, routingPolicy: "normal", credentialStatus: "ready", expiresAt: "2026-09-26T12:00:00Z",
      planType: "pro",
      state: { subscription: null, subscription_updated_at: null, subscription_error: null, all_models: false, reasoning_restrictions: {}, selections: [{ model: "claude-opus-5" }], catalog: [{ id: "claude-opus-5", display_name: "Claude Opus 5", max_input_tokens: 1000000, max_tokens: 128000, reasoning_levels: ["low", "medium", "high", "max"], default_reasoning_level: "high" }], catalog_updated_at: "2026-09-25T12:00:00Z", catalog_error: null, usage_updated_at: null, usage_error: null },
      quota: { observedAt: null, models: [], windows: [
        { name: "five_hour", utilization: 32, resetsAt: "2026-09-25T17:00:00Z", freshness: "fresh", exhausted: false },
        { name: "seven_day", utilization: null, resetsAt: null, freshness: "unknown", exhausted: false },
      ] },
    });
    await page.route("**/api/claude-accounts", route => fulfill(route, { accounts: [account] }));
    await page.route("**/api/claude-accounts/version", route => fulfill(route, { effectiveVersion: "2.1.282", discoveredVersion: "2.1.282", pinnedVersion: null, lastCheckedAt: null, lastChangedAt: null, error: null }));
    await page.goto(`${BASE_URL}/providers/src_claude_demo`);
    await expect(page.getByRole("heading", { name: "Research Claude", exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Pause", exact: true })).toBeVisible();
    await page.screenshot({ animations: "disabled", fullPage: true, path: test.info().outputPath(`claude-accounts-${width}.png`) });
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await page.getByRole("button", { name: "Settings", exact: true }).click();
    await expect(page.getByRole("spinbutton", { name: "Maximum concurrent requests" })).toBeVisible();
    await page.screenshot({ animations: "disabled", fullPage: true, path: test.info().outputPath(`claude-account-settings-${width}.png`) });
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await page.getByRole("button", { name: "Overview", exact: true }).click();
    await page.getByRole("button", { name: "Re-authenticate", exact: true }).click();
    await page.getByRole("menuitem", { name: "Sign in again", exact: true }).click();
    await expect(page.getByRole("dialog")).toBeVisible();
    await page.screenshot({ animations: "disabled", path: test.info().outputPath(`claude-reconnect-${width}.png`) });
    await page.keyboard.press("Escape");
    await page.route("**/api/claude-accounts/src_claude_demo/reset-grants", route => fulfill(route, {
      status: { eligible: true, at_limit: true, ineligible_reason: null, cooldown_until: null, grants: [{
        id: "launch-grant", label: "Claude usage reset", resets_total: 1, resets_left: 1,
        starts_at: null, ends_at: "2026-10-22T16:00:00Z", clears: ["five_hour", "seven_day"],
        paused: false, usable_now: true, use_requires_limit: true,
      }] }, operations: [], error: null,
    }));
    await page.getByRole("button", { name: "Reset grants", exact: true }).click();
    await expect(page.getByRole("button", { name: "Redeem grant", exact: true })).toBeEnabled();
    await page.screenshot({ animations: "disabled", path: test.info().outputPath(`claude-reset-grants-${width}.png`) });
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await page.getByRole("button", { name: "Redeem grant", exact: true }).click();
    await expect(page.getByRole("alertdialog")).toBeVisible();
    await page.screenshot({ animations: "disabled", path: test.info().outputPath(`claude-reset-confirm-${width}.png`) });
    await page.getByRole("button", { name: "Cancel", exact: true }).click();
    await page.keyboard.press("Escape");
    await page.goto(`${BASE_URL}/`);
    const claudeCard = page.locator('[data-testid="dashboard-account-card"][data-provider="claude"]');
    await expect(claudeCard).toBeVisible();
    await claudeCard.screenshot({ animations: "disabled", path: test.info().outputPath(`claude-dashboard-${width}.png`) });
  });
}

for (const width of [1440, 390]) {
  test(`openrouter accounts — ${width}`, async ({ page }) => {
    await page.setViewportSize({ width, height: 1000 });
    await applyTheme(page, "light");
    await interceptApi(page);
    const account = {
      id: "src_openrouter_demo", name: "Research", isEnabled: true, hasManagementKey: true, routingPolicy: "normal",
      state: {
        all_models: false,
        reasoning_restrictions: {},
        catalog_updated_at: "2026-09-25T12:00:00Z", catalog_error: null,
        key_updated_at: "2026-09-25T12:00:00Z", key_error: null,
        credits_updated_at: "2026-09-25T12:00:00Z", credits_error: null,
        credits: {total_credits: 100, total_usage: 24.50},
        key: {limit: 50, limit_remaining: 42.25, limit_reset: "monthly", usage: 7.75, is_free_tier: false,
          usage_daily: 1.25, usage_weekly: 4.50, usage_monthly: 7.75,
          free_model_daily_requests: {used: 12, limit: 1000, remaining: 988}},
        selections: [{model: "vendor/coder", contextWindow: 262144, maxOutputTokens: null, displayName: null}],
        catalog: [{id: "vendor/coder", name: "Coder", context_length: 1000000, image: null,
          pricing: {prompt: 0.0000005, input_cache_read: 0.00000005, completion: 0.000002},
          supported_parameters: ["tools", "reasoning"],
          architecture: {input_modalities: ["text", "image"], output_modalities: ["text"]},
          top_provider: {context_length: 1000000, max_completion_tokens: 64000},
          reasoning: {mandatory: true, supported_efforts: ["low", "high", "max"], default_effort: "high"}}],
      },
    };
    await page.route("**/api/openrouter-accounts", route => fulfill(route, {accounts: [account]}));
    await page.goto(`${BASE_URL}/providers/src_openrouter_demo`);
    await expect(page.getByTestId("openrouter-account-detail")).toBeVisible();
    if (width >= 1024) {
      await page.getByTestId("provider-rail").getByRole("link", { name: /Research/ }).scrollIntoViewIfNeeded();
    }
    await page.screenshot({animations: "disabled", path: path.join(SCREENSHOT_DIR, `openrouter-accounts-${width}.png`)});
    if (width < 640) {
      await page.getByTestId("openrouter-account-detail").scrollIntoViewIfNeeded();
      await page.screenshot({animations: "disabled", path: path.join(SCREENSHOT_DIR, `openrouter-account-detail-${width}.png`)});
    }
    await page.getByRole("button", {name: "Settings", exact: true}).click();
    await page.getByRole("button", {name: "Models (1)", exact: true}).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByLabel("Display name for vendor/coder")).toBeVisible();
    const box = await dialog.boundingBox();
    expect(box!.width).toBeLessThanOrEqual(width);
    await page.screenshot({animations: "disabled", path: path.join(SCREENSHOT_DIR, `openrouter-models-${width}.png`)});
    await page.keyboard.press("Escape");
    await page.goto(`${BASE_URL}/`);
    const openRouterCard = page.locator('[data-testid="dashboard-account-card"][data-provider="openrouter"]');
    await expect(openRouterCard).toBeVisible();
    await openRouterCard.scrollIntoViewIfNeeded();
    await page.screenshot({animations: "disabled", path: path.join(SCREENSHOT_DIR, `openrouter-dashboard-${width}.png`)});
    await page.getByRole("radio", {name: "View accounts as list"}).click();
    await expect(page.getByTestId("dashboard-account-list").getByText("Research", {exact: true})).toBeVisible();
    await page.getByTestId("dashboard-account-row").filter({has: page.getByText("Research", {exact: true})}).scrollIntoViewIfNeeded();
    await page.screenshot({animations: "disabled", path: path.join(SCREENSHOT_DIR, `openrouter-dashboard-list-${width}.png`)});
  });
}

for (const width of [1440, 390]) {
  test(`openrouter image picker — ${width}`, async ({ page }) => {
    await page.setViewportSize({ width, height: 1000 });
    await applyTheme(page, "light");
    await interceptApi(page);
    const account = createOpenRouterAccount();
    const id = "openai/gpt-image-2.5-sunburst";
    account.state.selections = [{model: id, contextWindow: 262144, maxOutputTokens: null, displayName: null}];
    account.state.catalog = [{
      id, name: "OpenAI: GPT Image 2.5 Sunburst", context_length: null,
      architecture: {input_modalities: ["text", "image"], output_modalities: ["image"]},
      pricing: {prompt: null, completion: null, input_cache_read: null}, supported_parameters: [],
      top_provider: {context_length: null, max_completion_tokens: null}, reasoning: null,
      image: {supports_streaming: true, endpoint_details: [{provider_name: "OpenAI", pricing: [
        {billable: "input_text", unit: "token", cost_usd: 0.000005, variant: null},
        {billable: "input_image", unit: "token", cost_usd: 0.000008, variant: null},
        {billable: "output_image", unit: "token", cost_usd: 0.00003, variant: null},
      ]}]},
    }];
    await page.route("**/api/openrouter-accounts", route => fulfill(route, {accounts: [account]}));
    await page.goto(`${BASE_URL}/providers/${account.id}/settings`);
    await expect(page.getByRole("button", {name: "Models (0)", exact: true})).toBeVisible();
    await page.getByRole("button", {name: "Image models (1)", exact: true}).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByText(/Public Images API only/)).toBeVisible();
    await expect(dialog.getByLabel(`Context cap for ${id}`)).toHaveCount(0);
    const box = await dialog.boundingBox();
    expect(box!.width).toBeLessThanOrEqual(width);
    await page.screenshot({animations: "disabled", path: test.info().outputPath("openrouter-images.png")});
    await dialog.getByRole("button", {name: "Capabilities", exact: true}).click();
    await page.getByRole("menuitemcheckbox", {name: "Image generation", exact: true}).click();
    await page.getByRole("menuitemcheckbox", {name: "Vision", exact: true}).click();
    await expect(page.getByRole("menuitemcheckbox", {name: "Vision", exact: true})).toBeChecked();
    await page.screenshot({animations: "disabled", path: test.info().outputPath("openrouter-capabilities.png")});
    await page.keyboard.press("Escape");
    await expect(dialog.getByText(/Public Images API only/)).toBeVisible();
  });
}

test("login", async ({ page }) => {
  await capture(page, {
    file: "login.jpg",
    theme: "light",
    route: "/",
    session: unauthenticatedSession,
    waitFor: 'input[type="password"]',
  });
});
