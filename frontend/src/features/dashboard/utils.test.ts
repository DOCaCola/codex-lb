import { describe, expect, it } from "vitest";

import { DashboardOverviewSchema } from "@/features/dashboard/schemas";
import type { AccountSummary, Depletion } from "@/features/dashboard/schemas";
import { createClaudeAccount, createClaudeQuotaWindow } from "@/features/claude/test-fixtures";
import {
  applySecondaryConstraint,
  buildClaudeQuotaRing,
  buildDashboardView,
  buildDepletionView,
  buildRemainingItems,
  sumRemaining,
  type RemainingItem,
  type WeeklyCreditPace,
} from "@/features/dashboard/utils";
import { createDashboardOverview } from "@/test/mocks/factories";
import { formatCompactAccountId } from "@/utils/account-identifiers";

function pricedCoverage(knownCostUsd: number) {
  return {
    knownCostUsd,
    pricedRequests: knownCostUsd > 0 ? 1 : 0,
    unpricedRequests: 0,
    unmeteredRequests: 0,
    coverageUnknown: false,
  };
}

function account(overrides: Partial<AccountSummary> & Pick<AccountSummary, "accountId" | "email">): AccountSummary {
  return {
    accountId: overrides.accountId,
    email: overrides.email,
    displayName: overrides.displayName ?? overrides.email,
    planType: overrides.planType ?? "plus",
    status: overrides.status ?? "active",
    limitWarmupEnabled: overrides.limitWarmupEnabled ?? false,
    creditPolicy: overrides.creditPolicy ?? "spend",
    limitWarmup: overrides.limitWarmup ?? null,
    turboUltrafast: overrides.turboUltrafast ?? true,
    turboAutoOff: overrides.turboAutoOff ?? true,
    turboModels: overrides.turboModels ?? [],
    fiveHourWindowIdle: overrides.fiveHourWindowIdle ?? false,
    usage: overrides.usage ?? null,
    resetAtPrimary: overrides.resetAtPrimary ?? null,
    resetAtSecondary: overrides.resetAtSecondary ?? null,
    resetAtMonthly: overrides.resetAtMonthly ?? null,
    windowMinutesPrimary: overrides.windowMinutesPrimary ?? null,
    windowMinutesSecondary: overrides.windowMinutesSecondary ?? null,
    windowMinutesMonthly: overrides.windowMinutesMonthly ?? null,
    capacityCreditsPrimary: overrides.capacityCreditsPrimary ?? null,
    remainingCreditsPrimary: overrides.remainingCreditsPrimary ?? null,
    capacityCreditsSecondary: overrides.capacityCreditsSecondary ?? null,
    remainingCreditsSecondary: overrides.remainingCreditsSecondary ?? null,
    capacityCreditsMonthly: overrides.capacityCreditsMonthly ?? null,
    remainingCreditsMonthly: overrides.remainingCreditsMonthly ?? null,
    auth: overrides.auth ?? null,
    additionalQuotas: overrides.additionalQuotas ?? [],
    isEmailDuplicate: overrides.isEmailDuplicate,
  };
}

describe("buildDepletionView", () => {
  it("returns null for null depletion", () => {
    expect(buildDepletionView(null)).toBeNull();
  });

  it("returns null for undefined depletion", () => {
    expect(buildDepletionView(undefined)).toBeNull();
  });

  it("returns null for safe risk level", () => {
    const depletion: Depletion = {
      risk: 0.1,
      riskLevel: "safe",
      burnRate: 0.5,
      safeUsagePercent: 90,
    };
    expect(buildDepletionView(depletion)).toBeNull();
  });

  it("returns view for warning risk level", () => {
    const depletion: Depletion = {
      risk: 0.5,
      riskLevel: "warning",
      burnRate: 1.5,
      safeUsagePercent: 45,
    };
    const view = buildDepletionView(depletion);
    expect(view).toEqual({
      safePercent: 45,
      riskLevel: "warning",
    });
  });

  it("returns view for danger risk level", () => {
    const depletion: Depletion = {
      risk: 0.75,
      riskLevel: "danger",
      burnRate: 2.5,
      safeUsagePercent: 30,
    };
    const view = buildDepletionView(depletion);
    expect(view).toEqual({
      safePercent: 30,
      riskLevel: "danger",
    });
  });

  it("returns view for critical risk level", () => {
    const depletion: Depletion = {
      risk: 0.95,
      riskLevel: "critical",
      burnRate: 5.0,
      safeUsagePercent: 20,
    };
    const view = buildDepletionView(depletion);
    expect(view).toEqual({
      safePercent: 20,
      riskLevel: "critical",
    });
  });
});

function remainingItem(overrides: Partial<RemainingItem> & Pick<RemainingItem, "accountId">): RemainingItem {
  return {
    accountId: overrides.accountId,
    label: overrides.label ?? overrides.accountId,
    labelSuffix: overrides.labelSuffix ?? "",
    isEmail: overrides.isEmail ?? false,
    value: overrides.value ?? 100,
    remainingPercent: overrides.remainingPercent === undefined ? 80 : overrides.remainingPercent,
    color: overrides.color ?? "#aaa",
  };
}

describe("applySecondaryConstraint", () => {
  it("no-op when 7d remaining credits >= 5h remaining credits", () => {
    const primary = [remainingItem({ accountId: "acc-1", value: 180, remainingPercent: 80 })];
    const secondary = [remainingItem({ accountId: "acc-1", value: 6000, remainingPercent: 79 })];

    const result = applySecondaryConstraint(primary, secondary);

    expect(result[0].value).toBe(180);
    expect(result[0].remainingPercent).toBe(80);
  });

  it("caps 5h to 7d absolute credits when 7d remaining < 5h remaining", () => {
    const primary = [remainingItem({ accountId: "acc-1", value: 200, remainingPercent: 90 })];
    const secondary = [remainingItem({ accountId: "acc-1", value: 75, remainingPercent: 1 })];

    const result = applySecondaryConstraint(primary, secondary);

    expect(result[0].value).toBe(75);
    expect(result[0].remainingPercent).toBeCloseTo(90 * (75 / 200));
  });

  it("zeros 5h when 7d is fully depleted", () => {
    const primary = [remainingItem({ accountId: "acc-1", value: 200, remainingPercent: 90 })];
    const secondary = [remainingItem({ accountId: "acc-1", value: 0, remainingPercent: 0 })];

    const result = applySecondaryConstraint(primary, secondary);

    expect(result[0].value).toBe(0);
    expect(result[0].remainingPercent).toBe(0);
  });

  it("no-op when 7d has plenty even with low percent (different capacity scales)", () => {
    const primary = [remainingItem({ accountId: "acc-1", value: 200, remainingPercent: 90 })];
    const secondary = [remainingItem({ accountId: "acc-1", value: 3780, remainingPercent: 50 })];

    const result = applySecondaryConstraint(primary, secondary);

    expect(result[0].value).toBe(200);
    expect(result[0].remainingPercent).toBe(90);
  });

  it("preserves null remainingPercent on capped items", () => {
    const primary = [remainingItem({ accountId: "acc-1", value: 200, remainingPercent: null })];
    const secondary = [remainingItem({ accountId: "acc-1", value: 50 })];

    const result = applySecondaryConstraint(primary, secondary);

    expect(result[0].value).toBe(50);
    expect(result[0].remainingPercent).toBeNull();
  });

  it("returns primary unchanged when no matching secondary account exists", () => {
    const primary = [remainingItem({ accountId: "acc-1", value: 200, remainingPercent: 90 })];
    const secondary = [remainingItem({ accountId: "acc-2", value: 0, remainingPercent: 0 })];

    const result = applySecondaryConstraint(primary, secondary);

    expect(result[0].value).toBe(200);
    expect(result[0].remainingPercent).toBe(90);
  });

  it("does not clamp primary when secondary data is missing", () => {
    const primary = [remainingItem({ accountId: "acc-1", value: 200, remainingPercent: 90 })];
    const secondary = [remainingItem({ accountId: "acc-1", value: 0, remainingPercent: null })];

    const result = applySecondaryConstraint(primary, secondary);

    expect(result[0].value).toBe(200);
    expect(result[0].remainingPercent).toBe(90);
  });

  it("handles multiple accounts independently", () => {
    const primary = [
      remainingItem({ accountId: "acc-1", value: 200, remainingPercent: 90 }),
      remainingItem({ accountId: "acc-2", value: 150, remainingPercent: 60 }),
    ];
    const secondary = [
      remainingItem({ accountId: "acc-1", value: 75, remainingPercent: 1 }),
      remainingItem({ accountId: "acc-2", value: 5000, remainingPercent: 70 }),
    ];

    const result = applySecondaryConstraint(primary, secondary);

    expect(result[0].value).toBe(75);
    expect(result[0].remainingPercent).toBeCloseTo(90 * (75 / 200));
    expect(result[1].value).toBe(150);
    expect(result[1].remainingPercent).toBe(60);
  });

  it("returns empty array when primary is empty", () => {
    const result = applySecondaryConstraint([], [remainingItem({ accountId: "acc-1" })]);
    expect(result).toEqual([]);
  });

  it("does not mutate original primary items", () => {
    const primary = [remainingItem({ accountId: "acc-1", value: 200, remainingPercent: 90 })];
    const secondary = [remainingItem({ accountId: "acc-1", value: 0, remainingPercent: 0 })];

    applySecondaryConstraint(primary, secondary);

    expect(primary[0].value).toBe(200);
    expect(primary[0].remainingPercent).toBe(90);
  });

  it("caps to zero when secondary items are all zero-valued", () => {
    const primary = [
      remainingItem({ accountId: "acc-1", value: 200, remainingPercent: 90 }),
      remainingItem({ accountId: "acc-2", value: 150, remainingPercent: 60 }),
    ];
    const secondary = [
      remainingItem({ accountId: "acc-1", value: 0, remainingPercent: 0 }),
      remainingItem({ accountId: "acc-2", value: 0, remainingPercent: 0 }),
    ];

    const result = applySecondaryConstraint(primary, secondary);

    expect(result[0].value).toBe(0);
    expect(result[1].value).toBe(0);
  });
});

describe("buildRemainingItems", () => {
  it("keeps default labels for non-duplicate accounts", () => {
    const items = buildRemainingItems(
      [
        account({ accountId: "acc-1", email: "one@example.com" }),
        account({ accountId: "acc-2", email: "two@example.com" }),
      ],
      null,
      "primary",
    );

    expect(items[0].label).toBe("one@example.com");
    expect(items[1].label).toBe("two@example.com");
  });

  it("appends compact account id only when backend marks the slot duplicate", () => {
    const duplicateA = "d48f0bfc-8ea6-48a7-8d76-d0e5ef1816c5_6f12b5d5";
    const duplicateB = "7f9de2ad-7621-4a6f-88bc-ec7f3d914701_91a95cee";
    const items = buildRemainingItems(
      [
        account({ accountId: duplicateA, email: "dup@example.com", isEmailDuplicate: false }),
        account({ accountId: duplicateB, email: "dup@example.com", isEmailDuplicate: true }),
        account({ accountId: "acc-3", email: "unique@example.com" }),
      ],
      null,
      "primary",
    );

    expect(items[0].label).toBe("dup@example.com");
    expect(items[0].labelSuffix).toBe("");
    expect(items[0].isEmail).toBe(true);
    expect(items[1].label).toBe("dup@example.com");
    expect(items[1].labelSuffix).toBe(` (${formatCompactAccountId(duplicateB, 5, 4)})`);
    expect(items[1].isEmail).toBe(true);
    expect(items[2].label).toBe("unique@example.com");
    expect(items[2].labelSuffix).toBe("");
    expect(items[2].isEmail).toBe(true);
  });

  it("omits monthly-only accounts from primary and secondary donuts", () => {
    const monthly = account({
      accountId: "acc-monthly",
      email: "monthly@example.com",
      planType: "free",
      usage: {
        primaryRemainingPercent: null,
        secondaryRemainingPercent: null,
        monthlyRemainingPercent: 88,
      },
      windowMinutesPrimary: null,
      windowMinutesSecondary: null,
      windowMinutesMonthly: 43_200,
    });

    expect(buildRemainingItems([monthly], null, "primary")).toEqual([]);
    expect(buildRemainingItems([monthly], null, "secondary")).toEqual([]);
  });
});

describe("sumRemaining", () => {
  it("returns 0 for empty array", () => {
    expect(sumRemaining([])).toBe(0);
  });

  it("sums positive values", () => {
    const items = [
      remainingItem({ accountId: "a", value: 120 }),
      remainingItem({ accountId: "b", value: 80 }),
    ];
    expect(sumRemaining(items)).toBe(200);
  });

  it("clamps negative values to 0 before summing", () => {
    const items = [
      remainingItem({ accountId: "a", value: 100 }),
      remainingItem({ accountId: "b", value: -30 }),
    ];
    expect(sumRemaining(items)).toBe(100);
  });

  it("returns 0 when all values are negative", () => {
    const items = [
      remainingItem({ accountId: "a", value: -10 }),
      remainingItem({ accountId: "b", value: -20 }),
    ];
    expect(sumRemaining(items)).toBe(0);
  });
});

describe("buildDashboardView", () => {
  it.each([
    { primaryCap: null, weeklyCap: 1, weeklyRemaining: 7560, usable: 75.6, reserved: 149.4 },
    { primaryCap: 50, weeklyCap: 1, weeklyRemaining: 7560, usable: 75.6, reserved: 149.4 },
    { primaryCap: null, weeklyCap: null, weeklyRemaining: 75.6, usable: 75.6, reserved: 0 },
    { primaryCap: 20, weeklyCap: null, weeklyRemaining: 100, usable: 45, reserved: 55 },
    { primaryCap: 50, weeklyCap: 99, weeklyRemaining: 100, usable: 24.4, reserved: 75.6 },
    { primaryCap: 50, weeklyCap: 99, weeklyRemaining: 0, usable: 0, reserved: 0 },
  ])("separates consumed and reserved credits across both quota windows: %j", (fixture) => {
    const summary = {
      ...account({ accountId: "reserve", email: "reserve@example.test" }),
      windowMinutesPrimary: 300, windowMinutesSecondary: 10080,
      capacityCreditsPrimary: 225, capacityCreditsSecondary: 7560,
      effectiveLimitPrimary: fixture.primaryCap, effectiveLimitSecondary: fixture.weeklyCap,
      usage: { primaryRemainingPercent: 100, secondaryRemainingPercent: fixture.weeklyRemaining / 75.6 },
    };
    const overview = createDashboardOverview({
      accounts: [summary],
      windows: {
        primary: { windowKey: "primary", windowMinutes: 300, accounts: [
          { accountId: "reserve", capacityCredits: 225, remainingCredits: 225, remainingPercentAvg: 100 },
        ] },
        secondary: { windowKey: "secondary", windowMinutes: 10080, accounts: [
          { accountId: "reserve", capacityCredits: 7560, remainingCredits: fixture.weeklyRemaining,
            remainingPercentAvg: fixture.weeklyRemaining / 75.6 },
        ] },
      },
    });
    const view = buildDashboardView(overview);
    expect(view.primaryUsageItems[0].value).toBeCloseTo(fixture.usable);
    expect(view.primaryUsageItems[0].reservedValue ?? 0).toBeCloseTo(fixture.reserved);
    expect(view.primaryTotal).toBeCloseTo(fixture.usable);
  });

  function serverWeeklyPace(overrides: Partial<WeeklyCreditPace> = {}): WeeklyCreditPace {
    return {
      unit: "credits",
      totalFullCredits: 100_800,
      totalActualRemainingCredits: 42_336,
      totalExpectedRemainingCredits: 60_480,
      actualUsedPercent: 58,
      scheduledUsedPercent: 40,
      deltaPercent: 18,
      scheduleGapCredits: 18_144,
      smoothedDeltaPercent: 18,
      smoothedScheduleGapCredits: 18_144,
      paceGapSmoothingMinutes: 30,
      overPlanCredits: 18_144,
      projectedShortfallCredits: 0,
      pauseForBreakEvenHours: null,
      paceMultiplier: null,
      throttleToPercent: null,
      reduceByPercent: null,
      proAccountEquivalentToCoverOverPlan: null,
      proAccountsToCoverOverPlan: null,
      projectedDepletionHours: null,
      projectedMinimumRemainingCredits: 12_000,
      forecastBurnRateCreditsPerHour: 6_000,
      scheduledBurnRateCreditsPerHour: 600,
      status: "on_track",
      accountCount: 2,
      staleAccountCount: 0,
      inactiveAccountCount: 0,
      confidence: "high",
      ...overrides,
    };
  }

  it("parses runway fields from a raw wire overview payload into the view end to end", () => {
    // Raw camelCase wire shape, deliberately untyped: it must survive
    // DashboardOverviewSchema.parse, not be injected after parsing.
    const rawWirePace = {
      unit: "credits",
      totalFullCredits: 100_800,
      totalActualRemainingCredits: 8_064,
      totalExpectedRemainingCredits: 60_480,
      actualUsedPercent: 92,
      scheduledUsedPercent: 40,
      deltaPercent: 52,
      scheduleGapCredits: 52_416,
      smoothedDeltaPercent: 52,
      smoothedScheduleGapCredits: 52_416,
      paceGapSmoothingMinutes: 30,
      overPlanCredits: 52_416,
      projectedShortfallCredits: 0,
      pauseForBreakEvenHours: null,
      paceMultiplier: null,
      throttleToPercent: 28,
      reduceByPercent: 72,
      proAccountEquivalentToCoverOverPlan: null,
      proAccountsToCoverOverPlan: null,
      projectedDepletionHours: null,
      projectedMinimumRemainingCredits: 0,
      forecastBurnRateCreditsPerHour: 1_200,
      scheduledBurnRateCreditsPerHour: 600,
      runwayStatus: "runs_dry",
      headroomPercent: 8,
      headroomCredits: 8_064,
      burnRateRecentCreditsPerHour: 1_200,
      depletionEtaHours: 6.7,
      nextReliefInHours: 26,
      nextReliefCredits: 50_400,
      resetEvents: [{ at: "2026-01-08T14:00:00+00:00", creditsReturned: 50_400 }],
      saturatedAccountCount: 1,
      addProAccounts: 2,
      status: "on_track",
      accountCount: 2,
      staleAccountCount: 0,
      inactiveAccountCount: 0,
      confidence: "high",
    };
    const topConsumers = {
      codex: [
        {
          apiKeyId: "key_hermes_prod",
          name: "hermes-prod",
          requests: 12_400,
          billableTokens: 9_800_000,
          cachedTokens: 4_000_000,
          dominantModel: "gpt-5.2-codex",
          costCoverage: { knownCostUsd: 12.5, pricedRequests: 12_400, unpricedRequests: 0, unmeteredRequests: 0, coverageUnknown: false },
          costBuckets: [0, 0, 0, 0, 0, 0, 0, 0, 0, 2.5, 4, 6],
        },
      ],
      claude: [],
      antigravity: [],
    };
    const rawOverview: unknown = JSON.parse(
      JSON.stringify({ ...createDashboardOverview(), weeklyCreditPace: rawWirePace, topConsumers }),
    );

    const overview = DashboardOverviewSchema.parse(rawOverview);
    const view = buildDashboardView(overview, {});

    const pace = view.weeklyCreditPace;
    expect(pace).not.toBeNull();
    expect(pace?.runwayStatus).toBe("runs_dry");
    expect(pace?.headroomPercent).toBe(8);
    expect(pace?.headroomCredits).toBe(8_064);
    expect(pace?.burnRateRecentCreditsPerHour).toBe(1_200);
    expect(pace?.depletionEtaHours).toBeCloseTo(6.7);
    expect(pace?.nextReliefInHours).toBe(26);
    expect(pace?.nextReliefCredits).toBe(50_400);
    expect(pace?.resetEvents).toEqual([{ at: "2026-01-08T14:00:00+00:00", creditsReturned: 50_400 }]);
    expect(pace?.saturatedAccountCount).toBe(1);
    expect(pace?.addProAccounts).toBe(2);
    expect(pace?.status).toBe("on_track");
    expect(pace?.scheduleGapCredits).toBe(52_416);
    expect(view.topConsumers).toEqual(topConsumers);
  });

  it("parses an old-backend overview payload without runway fields and keeps the legacy shape", () => {
    // serverWeeklyPace() carries only the legacy fields; the JSON round-trip
    // turns it into raw wire data before the schema parse.
    const rawOverview: unknown = JSON.parse(
      JSON.stringify({ ...createDashboardOverview(), weeklyCreditPace: serverWeeklyPace() }),
    );

    const overview = DashboardOverviewSchema.parse(rawOverview);
    const view = buildDashboardView(overview, {});

    const pace = view.weeklyCreditPace;
    expect(pace).not.toBeNull();
    expect(pace?.status).toBe("on_track");
    expect(pace?.scheduleGapCredits).toBe(18_144);
    expect(pace?.runwayStatus).toBeUndefined();
    expect(pace?.headroomPercent).toBeUndefined();
    expect(pace?.headroomCredits).toBeUndefined();
    expect(pace?.resetEvents).toBeUndefined();
  });

  it("keeps the overview weekly pace when the projections refinement is null", () => {
    const overviewPace = serverWeeklyPace({ runwayStatus: "safe" });
    const overview = { ...createDashboardOverview(), weeklyCreditPace: overviewPace };

    const view = buildDashboardView(overview, {}, {
      weeklyCreditPace: null,
      claudeWeeklyPace: null,
      antigravityWeeklyPace: [],
      topConsumers: { codex: [], claude: [], antigravity: [] },
    });

    expect(view.weeklyCreditPace).toBe(overviewPace);
  });

  it("prefers the fresh overview weekly pace over a retained projections copy", () => {
    // TanStack Query keeps the last successful projections payload across
    // later failures; a stale "safe" copy must not mask a fresh "runs_dry".
    const overviewPace = serverWeeklyPace({ runwayStatus: "runs_dry", headroomPercent: 4, headroomCredits: 4_032 });
    const staleProjectionsPace = serverWeeklyPace({ runwayStatus: "safe", headroomPercent: 40, headroomCredits: 40_320 });
    const overview = { ...createDashboardOverview(), weeklyCreditPace: overviewPace };

    const view = buildDashboardView(overview, {}, {
      weeklyCreditPace: staleProjectionsPace,
      claudeWeeklyPace: null,
      antigravityWeeklyPace: [],
      topConsumers: { codex: [], claude: [], antigravity: [] },
    });

    expect(view.weeklyCreditPace).toBe(overviewPace);
  });

  it("uses the projections weekly pace when the overview omits the field (older backend)", () => {
    const overview = createDashboardOverview();
    expect(overview.weeklyCreditPace).toBeUndefined();
    const projectionsPace = serverWeeklyPace({ runwayStatus: "safe", headroomPercent: 40, headroomCredits: 40_320 });

    const view = buildDashboardView(overview, {}, {
      weeklyCreditPace: projectionsPace,
      claudeWeeklyPace: null,
      antigravityWeeklyPace: [],
      topConsumers: { codex: [], claude: [], antigravity: [] },
    });

    expect(view.weeklyCreditPace).toBe(projectionsPace);
  });

  it("uses the projections weekly pace when the overview serves an explicit null (older backend)", () => {
    // Old backends serve `weeklyCreditPace: null` rather than omitting the
    // field, so a served null must not be read as an authoritative "no pace".
    const overview = { ...createDashboardOverview(), weeklyCreditPace: null };
    const projectionsPace = serverWeeklyPace({ runwayStatus: "safe", headroomPercent: 40, headroomCredits: 40_320 });

    const view = buildDashboardView(overview, {}, {
      weeklyCreditPace: projectionsPace,
      claudeWeeklyPace: null,
      antigravityWeeklyPace: [],
      topConsumers: { codex: [], claude: [], antigravity: [] },
    });

    expect(view.weeklyCreditPace).toBe(projectionsPace);
  });

  it("prefers backend weekly credit pace when the overview provides it", () => {
    const serverPace: WeeklyCreditPace = {
      unit: "credits",
      totalFullCredits: 50_400,
      totalActualRemainingCredits: 38_304,
      totalExpectedRemainingCredits: 41_904,
      actualUsedPercent: 24,
      scheduledUsedPercent: 16.86,
      deltaPercent: 7.14,
      scheduleGapCredits: 3_600,
      smoothedDeltaPercent: 7.14,
      smoothedScheduleGapCredits: 3_600,
      paceGapSmoothingMinutes: 30,
      overPlanCredits: 3_600,
      projectedShortfallCredits: 0,
      pauseForBreakEvenHours: null,
      paceMultiplier: 0,
      throttleToPercent: null,
      reduceByPercent: null,
      proAccountEquivalentToCoverOverPlan: null,
      proAccountsToCoverOverPlan: null,
      projectedDepletionHours: null,
      projectedMinimumRemainingCredits: 38_304,
      forecastBurnRateCreditsPerHour: 0,
      scheduledBurnRateCreditsPerHour: 300,
      status: "ahead",
      accountCount: 1,
      staleAccountCount: 0,
      inactiveAccountCount: 0,
      confidence: "high",
    };
    const overview = createDashboardOverview({
      accounts: [
        account({
          accountId: "acc-server-pace",
          email: "pace@example.com",
          capacityCreditsSecondary: 50_400,
          remainingCreditsSecondary: 50_400,
          resetAtSecondary: "2026-01-14T12:00:00Z",
          windowMinutesSecondary: 10_080,
        }),
      ],
    });

    const view = buildDashboardView({ ...overview, weeklyCreditPace: serverPace }, {});

    expect(view.weeklyCreditPace).toBe(serverPace);
  });

  it("shows no weekly pace when the server serves none, even with weekly account data", () => {
    const weeklyResetAt = new Date(Date.now() + 3.5 * 24 * 60 * 60 * 1000).toISOString();
    const overview = createDashboardOverview({
      weeklyCreditPace: null,
      accounts: [
        account({
          accountId: "acc-null-server-pace",
          email: "null-pace@example.com",
          usage: {
            primaryRemainingPercent: null,
            secondaryRemainingPercent: 50,
          },
          capacityCreditsSecondary: 50_400,
          remainingCreditsSecondary: 25_200,
          resetAtSecondary: weeklyResetAt,
          windowMinutesSecondary: 10_080,
        }),
      ],
    });

    const view = buildDashboardView(overview, {});

    expect(view.weeklyCreditPace).toBeNull();
  });

  it("keeps donut totals anchored to window capacity even when displayed slices are constrained", () => {
    const overview = createDashboardOverview({
      accounts: [
        account({
          accountId: "acc-1",
          email: "one@example.com",
          usage: {
            primaryRemainingPercent: 90,
            secondaryRemainingPercent: 1,
          },
          resetAtPrimary: null,
          resetAtSecondary: null,
          windowMinutesPrimary: 300,
          windowMinutesSecondary: 10080,
        }),
        account({
          accountId: "acc-2",
          email: "two@example.com",
          usage: {
            primaryRemainingPercent: 60,
            secondaryRemainingPercent: 70,
          },
          resetAtPrimary: null,
          resetAtSecondary: null,
          windowMinutesPrimary: 300,
          windowMinutesSecondary: 10080,
        }),
      ],
      summary: {
        primaryWindow: {
          remainingPercent: 75,
          capacityCredits: 450,
          remainingCredits: 337.5,
          resetAt: null,
          windowMinutes: 300,
        },
        secondaryWindow: {
          remainingPercent: 35.5,
          capacityCredits: 15120,
          remainingCredits: 5370,
          resetAt: null,
          windowMinutes: 10080,
        },
        cost: {
          currency: "USD",
          totalUsd: 1.82,
          costCoverage: pricedCoverage(1.82),
        },
        metrics: {
          requests: 228,
          conversations: 0,
          conversationRequests: 0,
          tokens: 45000,
          cachedInputTokens: 8200,
          errorRate: 0.028,
          errorCount: 6,
          topError: "rate_limit_exceeded",
        },
      },
    });

    const view = buildDashboardView(overview, {});

    expect(view.primaryUsageItems).toHaveLength(2);
    expect(view.primaryUsageItems[0]?.value).toBeCloseTo(75.6);
    expect(view.primaryUsageItems[1]?.value).toBeCloseTo(135);
    expect(overview.summary.primaryWindow.capacityCredits).toBe(450);
    expect(overview.summary.secondaryWindow?.capacityCredits).toBe(15120);
    expect(view.primaryUsageItems.reduce((total, item) => total + item.value, 0)).toBeCloseTo(210.6);
  });

  it("keeps primary totals intact for accounts without secondary usage data", () => {
    const overview = createDashboardOverview({
      accounts: [
        account({
          accountId: "acc-1",
          email: "one@example.com",
          usage: {
            primaryRemainingPercent: 90,
            secondaryRemainingPercent: null,
          },
          resetAtPrimary: null,
          resetAtSecondary: null,
          windowMinutesPrimary: 300,
          windowMinutesSecondary: null,
        }),
      ],
      windows: {
        primary: {
          windowKey: "primary",
          windowMinutes: 300,
          accounts: [
            {
              accountId: "acc-1",
              remainingPercentAvg: 90,
              capacityCredits: 225,
              remainingCredits: 202.5,
            },
          ],
        },
        secondary: {
          windowKey: "secondary",
          windowMinutes: 10080,
          accounts: [
            {
              accountId: "acc-1",
              remainingPercentAvg: null,
              capacityCredits: 7560,
              remainingCredits: 0,
            },
          ],
        },
      },
      summary: {
        primaryWindow: {
          remainingPercent: 90,
          capacityCredits: 225,
          remainingCredits: 202.5,
          resetAt: null,
          windowMinutes: 300,
        },
        secondaryWindow: {
          remainingPercent: 0,
          capacityCredits: 7560,
          remainingCredits: 0,
          resetAt: null,
          windowMinutes: 10080,
        },
        cost: {
          currency: "USD",
          totalUsd: 1.82,
          costCoverage: pricedCoverage(1.82),
        },
        metrics: {
          requests: 228,
          conversations: 0,
          conversationRequests: 0,
          tokens: 45000,
          cachedInputTokens: 8200,
          errorRate: 0.028,
          errorCount: 6,
          topError: "rate_limit_exceeded",
        },
      },
    });

    const view = buildDashboardView(overview, {});

    expect(view.primaryUsageItems).toHaveLength(1);
    expect(view.primaryUsageItems[0]?.value).toBeCloseTo(202.5);
    expect(view.primaryUsageItems[0]?.remainingPercent).toBe(90);
    expect(overview.summary.primaryWindow.capacityCredits).toBe(225);
  });

  it("adds account burn rate from per-account window consumption", () => {
    const overview = createDashboardOverview({
      accounts: [
        account({
          accountId: "acc-1",
          email: "one@example.com",
          usage: {
            primaryRemainingPercent: 50,
            secondaryRemainingPercent: 25,
          },
          resetAtPrimary: null,
          resetAtSecondary: null,
          windowMinutesPrimary: 300,
          windowMinutesSecondary: 10080,
        }),
        account({
          accountId: "acc-2",
          email: "two@example.com",
          usage: {
            primaryRemainingPercent: 80,
            secondaryRemainingPercent: 100,
          },
          resetAtPrimary: null,
          resetAtSecondary: null,
          windowMinutesPrimary: 300,
          windowMinutesSecondary: 10080,
        }),
      ],
    });

    const view = buildDashboardView(overview, {});
    const burn = view.stats[3];

    expect(burn.label).toBe("Account burn");
    expect(burn.value).toBe("0.8");
    expect(burn.unit).toBe("Plus / 7d");
    expect(burn.meta).toBe("0.7 per 5h");
    expect(burn.description).toBe("Projected account-equivalents: 0.7/5h · 0.8/7d");
    expect(view.stats[4]?.label).toBe("Error rate (7d)");
  });

  it("can hide the account burn rate card", () => {
    const overview = createDashboardOverview();

    const view = buildDashboardView(overview, {
      showAccountBurnrate: false,
    });

    expect(view.stats.map((stat) => stat.label)).not.toContain("Account burn");
    expect(view.stats).toHaveLength(4);
  });

  it("counts quota-exceeded secondary windows as fully burned", () => {
    const overview = createDashboardOverview({
      accounts: [
        account({
          accountId: "acc-1",
          email: "one@example.com",
          status: "quota_exceeded",
          usage: {
            primaryRemainingPercent: 100,
            secondaryRemainingPercent: 80,
          },
          resetAtPrimary: null,
          resetAtSecondary: null,
          windowMinutesPrimary: 300,
          windowMinutesSecondary: 10080,
        }),
      ],
    });

    const view = buildDashboardView(overview, {});
    const burn = view.stats[3];

    expect(burn.value).toBe("1.0");
    expect(burn.meta).toBe("0.0 per 5h");
  });

  it("shows only the averaged cost text on the estimated cost card", () => {
    const weeklyView = buildDashboardView(
      createDashboardOverview({
        summary: {
          primaryWindow: {
            remainingPercent: 63.5,
            capacityCredits: 225,
            remainingCredits: 142.875,
            resetAt: null,
            windowMinutes: 300,
          },
          secondaryWindow: {
            remainingPercent: 55.2,
            capacityCredits: 7560,
            remainingCredits: 4173.12,
            resetAt: null,
            windowMinutes: 10080,
          },
          cost: {
            currency: "USD",
            totalUsd: 56,
            costCoverage: pricedCoverage(56),
          },
          metrics: {
            requests: 228,
            conversations: 0,
            conversationRequests: 0,
            tokens: 45000,
            cachedInputTokens: 8200,
            errorRate: 0.028,
            errorCount: 6,
            topError: "rate_limit_exceeded",
          },
        },
      }),
      {},
    );

    const dailyView = buildDashboardView(
      createDashboardOverview({
        timeframe: {
          key: "1d",
          windowMinutes: 1440,
          bucketSeconds: 3600,
          bucketCount: 24,
        },
        summary: {
          primaryWindow: {
            remainingPercent: 63.5,
            capacityCredits: 225,
            remainingCredits: 142.875,
            resetAt: null,
            windowMinutes: 300,
          },
          secondaryWindow: {
            remainingPercent: 55.2,
            capacityCredits: 7560,
            remainingCredits: 4173.12,
            resetAt: null,
            windowMinutes: 10080,
          },
          cost: {
            currency: "USD",
            totalUsd: 24,
            costCoverage: pricedCoverage(24),
          },
          metrics: {
            requests: 228,
            conversations: 0,
            conversationRequests: 0,
            tokens: 45000,
            cachedInputTokens: 8200,
            errorRate: 0.028,
            errorCount: 6,
            topError: "rate_limit_exceeded",
          },
        },
      }),
      {},
    );

    expect(weeklyView.stats[2]?.meta).toBe("Avg/day $8.00");
    expect(dailyView.stats[2]?.meta).toBe("Avg/hr $1.00");
  });

  it("adds previous-window comparison indicators to requests tokens and cost cards", () => {
    const overview = createDashboardOverview();

    const view = buildDashboardView(
      {
        ...overview,
        summary: {
          ...overview.summary,
          metrics: {
            requests: 1500,
            conversations: 0,
            conversationRequests: 0,
            tokens: 450,
            cachedInputTokens: 0,
            errorRate: 0.028,
            errorCount: 6,
            topError: "rate_limit_exceeded",
          },
          cost: {
            currency: "USD",
            totalUsd: 15,
            costCoverage: pricedCoverage(15),
          },
          comparison: {
            canCompare: true,
            previous: {
              requests: 1000,
              tokens: 900,
              costUsd: 10,
              costCoverage: pricedCoverage(10),
            },
          },
        },
      },
      {},
    );

    expect(view.stats[0]?.comparison).toEqual({ text: "▲ 50%", tone: "positive" });
    expect(view.stats[1]?.comparison).toEqual({ text: "▼ 50%", tone: "negative" });
    expect(view.stats[2]?.comparison).toEqual({ text: "▲ 50%", tone: "positive" });
    expect(view.stats[view.stats.length - 1]?.comparison).toBeUndefined();
  });

  it("shows a plain estimated subtotal and average without an incomplete comparison", () => {
    const overview = createDashboardOverview();
    const incomplete = { ...pricedCoverage(15), pricedRequests: 3, unpricedRequests: 2 };

    const view = buildDashboardView(
      {
        ...overview,
        summary: {
          ...overview.summary,
          cost: { currency: "USD", totalUsd: 15, costCoverage: incomplete },
          comparison: {
            canCompare: true,
            previous: { requests: 1000, tokens: 900, costUsd: 10, costCoverage: pricedCoverage(10) },
          },
        },
      },
      {},
    );

    expect(view.stats[2]?.value).toBe("$15.00");
    expect(view.stats[2]?.label).toBe("Est. API Cost (7d)");
    expect(view.stats[2]?.meta).toBe("Avg/day $2.14");
    expect(view.stats[2]?.comparison).toBeUndefined();
  });

  it("shows an unknown cost card when no request was priced", () => {
    const overview = createDashboardOverview();
    const unknown = { ...pricedCoverage(0), unmeteredRequests: 4 };

    const view = buildDashboardView(
      {
        ...overview,
        summary: { ...overview.summary, cost: { currency: "USD", totalUsd: 0, costCoverage: unknown } },
      },
      {},
    );

    expect(view.stats[2]?.value).toBe("Unknown");
    expect(view.stats[2]?.meta).toBe("API-equivalent estimate");
  });

  it("hides comparison indicators for sub-percent deltas that would round to 0%", () => {
    const overview = createDashboardOverview();

    const view = buildDashboardView(
      {
        ...overview,
        summary: {
          ...overview.summary,
          metrics: {
            requests: 1001,
            conversations: 0,
            conversationRequests: 0,
            tokens: 999,
            cachedInputTokens: 0,
            errorRate: 0.028,
            errorCount: 6,
            topError: "rate_limit_exceeded",
          },
          cost: {
            currency: "USD",
            totalUsd: 10.04,
            costCoverage: pricedCoverage(10.04),
          },
          comparison: {
            canCompare: true,
            previous: {
              requests: 1000,
              tokens: 1000,
              costUsd: 10,
              costCoverage: pricedCoverage(10),
            },
          },
        },
      },
      {},
    );

    expect(view.stats[0]?.comparison).toBeUndefined();
    expect(view.stats[1]?.comparison).toBeUndefined();
    expect(view.stats[2]?.comparison).toBeUndefined();
  });

  it("hides previous-window comparison indicators when comparison is unavailable or previous totals are zero", () => {
    const overview = createDashboardOverview();

    const unavailableView = buildDashboardView(
      {
        ...overview,
        summary: {
          ...overview.summary,
          comparison: {
            canCompare: false,
            previous: {
              requests: 1000,
              tokens: 1000,
              costUsd: 10,
              costCoverage: pricedCoverage(10),
            },
          },
        },
      },
      {},
    );

    expect(unavailableView.stats[0]?.comparison).toBeUndefined();
    expect(unavailableView.stats[1]?.comparison).toBeUndefined();
    expect(unavailableView.stats[2]?.comparison).toBeUndefined();

    const zeroPreviousView = buildDashboardView(
      {
        ...overview,
        summary: {
          ...overview.summary,
          comparison: {
            canCompare: true,
            previous: {
              requests: 0,
              tokens: 0,
              costUsd: 0,
              costCoverage: pricedCoverage(0),
            },
          },
        },
      },
      {},
    );

    expect(zeroPreviousView.stats[0]?.comparison).toBeUndefined();
    expect(zeroPreviousView.stats[1]?.comparison).toBeUndefined();
    expect(zeroPreviousView.stats[2]?.comparison).toBeUndefined();
  });

  it("places Conversations stat after Est. API Cost and before optional burn-rate/Error Rate", () => {
    const overview = createDashboardOverview({
      summary: {
        primaryWindow: {
          remainingPercent: 80,
          capacityCredits: 100,
          remainingCredits: 80,
          resetAt: null,
          windowMinutes: 300,
        },
        secondaryWindow: null,
        cost: { currency: "USD", totalUsd: 12.5, costCoverage: pricedCoverage(12.5) },
        metrics: {
          requests: 500,
          conversationRequests: 0,
          tokens: 2000,
          cachedInputTokens: 300,
          errorRate: 0.02,
          errorCount: 10,
          topError: null,
          conversations: 42,
        },
      },
    });

    const viewWithoutBurn = buildDashboardView(overview, {});

    const costIdx = viewWithoutBurn.stats.findIndex((s) => s.label.includes("Est. API Cost"));
    const convIdx = viewWithoutBurn.stats.findIndex((s) => s.label.includes("Conversations"));
    const errorIdx = viewWithoutBurn.stats.findIndex((s) => s.label.includes("Error rate"));

    expect(convIdx).toBeGreaterThan(costIdx);
    expect(convIdx).toBeGreaterThan(-1);
    expect(errorIdx).toBeGreaterThan(convIdx);

    // With burn-rate enabled, conversation should still be between cost and burn-rate
    const viewWithBurn = buildDashboardView(overview, { showAccountBurnrate: true });

    const costIdxB = viewWithBurn.stats.findIndex((s) => s.label.includes("Est. API Cost"));
    const convIdxB = viewWithBurn.stats.findIndex((s) => s.label.includes("Conversations"));
    const burnIdxB = viewWithBurn.stats.findIndex((s) => s.label.includes("Account burn"));
    const errorIdxB = viewWithBurn.stats.findIndex((s) => s.label.includes("Error rate"));

    expect(convIdxB).toBeGreaterThan(costIdxB);
    expect(burnIdxB).toBeGreaterThan(convIdxB);
    expect(errorIdxB).toBeGreaterThan(burnIdxB);
  });

  it("omits Conversations stat when metrics.conversations is null/undefined", () => {
    const overview = createDashboardOverview({
      summary: {
        primaryWindow: {
          remainingPercent: 80,
          capacityCredits: 100,
          remainingCredits: 80,
          resetAt: null,
          windowMinutes: 300,
        },
        secondaryWindow: null,
        cost: { currency: "USD", totalUsd: 12.5, costCoverage: pricedCoverage(12.5) },
        metrics: {
          requests: 500,
          conversationRequests: 0,
          tokens: 2000,
          cachedInputTokens: 300,
          errorRate: 0.02,
          errorCount: 10,
          topError: null,
          conversations: null,
        },
      },
    });

    const view = buildDashboardView(overview, {});
    const convIdx = view.stats.findIndex((s) => s.label.includes("Conversations"));
    expect(convIdx).toBe(-1);
  });

  it("omits Conversations stat when metrics.conversations is entirely absent", () => {
    const overview = createDashboardOverview({
      summary: {
        primaryWindow: {
          remainingPercent: 80,
          capacityCredits: 100,
          remainingCredits: 80,
          resetAt: null,
          windowMinutes: 300,
        },
        secondaryWindow: null,
        cost: { currency: "USD", totalUsd: 12.5, costCoverage: pricedCoverage(12.5) },
        metrics: {
          requests: 500,
          conversationRequests: 0,
          tokens: 2000,
          cachedInputTokens: 300,
          errorRate: 0.02,
          errorCount: 10,
          topError: null,
        } as Record<string, unknown>,
      },
    } as Parameters<typeof buildDashboardView>[0]);

    const view = buildDashboardView(overview, {});
    const convIdx = view.stats.findIndex((s) => s.label.includes("Conversations"));
    expect(convIdx).toBe(-1);
  });

  it("formats Conversations stat as integer with thousand grouping, not compact abbreviation", () => {
    const overview = createDashboardOverview({
      summary: {
        primaryWindow: {
          remainingPercent: 80,
          capacityCredits: 100,
          remainingCredits: 80,
          resetAt: null,
          windowMinutes: 300,
        },
        secondaryWindow: null,
        cost: { currency: "USD", totalUsd: 12.5, costCoverage: pricedCoverage(12.5) },
        metrics: {
          requests: 500,
          conversationRequests: 0,
          tokens: 2000,
          cachedInputTokens: 300,
          errorRate: 0.02,
          errorCount: 10,
          topError: null,
          conversations: 1200,
        },
      },
    });

    const view = buildDashboardView(overview, {});
    const convStat = view.stats.find((s) => s.label.includes("Conversations"));
    expect(convStat?.value).toBe("1,200");
    expect(convStat?.meta).toBe("Avg req/conv 0.0");
  });

  it("formats Conversations stat above 1000 as grouped integer, not as '1.2K'", () => {
    const overview = createDashboardOverview({
      summary: {
        primaryWindow: {
          remainingPercent: 80,
          capacityCredits: 100,
          remainingCredits: 80,
          resetAt: null,
          windowMinutes: 300,
        },
        secondaryWindow: null,
        cost: { currency: "USD", totalUsd: 12.5, costCoverage: pricedCoverage(12.5) },
        metrics: {
          requests: 500,
          conversationRequests: 0,
          tokens: 2000,
          cachedInputTokens: 300,
          errorRate: 0.02,
          errorCount: 10,
          topError: null,
          conversations: 1523,
        },
      },
    });

    const view = buildDashboardView(overview, {});
    const convStat = view.stats.find((s) => s.label.includes("Conversations"));
    expect(convStat?.value).toBe("1,523");
    // Must not use compact format
    expect(convStat?.value).not.toContain("K");
    expect(convStat?.value).not.toContain(".");
  });

  it("renders Avg req/conv metadata with one decimal ratio", () => {
    const overview = createDashboardOverview({
      summary: {
        primaryWindow: {
          remainingPercent: 80,
          capacityCredits: 100,
          remainingCredits: 80,
          resetAt: null,
          windowMinutes: 300,
        },
        secondaryWindow: null,
        cost: { currency: "USD", totalUsd: 12.5, costCoverage: pricedCoverage(12.5) },
        metrics: {
          requests: 500,
          tokens: 2000,
          cachedInputTokens: 300,
          errorRate: 0.02,
          errorCount: 10,
          topError: null,
          conversations: 2,
          conversationRequests: 5,
        },
      },
    } as Parameters<typeof buildDashboardView>[0]);

    const view = buildDashboardView(overview, {});
    const convStat = view.stats.find((s) => s.label.includes("Active Conversations"));
    expect(convStat).toBeDefined();
    expect(convStat?.label).toBe("Active Conversations (7d)");
    expect(convStat?.meta).toBe("Avg req/conv 2.5");
  });

  it("renders em-dash Avg req/conv metadata when conversations is zero", () => {
    const overview = createDashboardOverview({
      summary: {
        primaryWindow: {
          remainingPercent: 80,
          capacityCredits: 100,
          remainingCredits: 80,
          resetAt: null,
          windowMinutes: 300,
        },
        secondaryWindow: null,
        cost: { currency: "USD", totalUsd: 12.5, costCoverage: pricedCoverage(12.5) },
        metrics: {
          requests: 500,
          tokens: 2000,
          cachedInputTokens: 300,
          errorRate: 0.02,
          errorCount: 10,
          topError: null,
          conversations: 0,
          conversationRequests: 4,
        },
      },
    } as Parameters<typeof buildDashboardView>[0]);

    const view = buildDashboardView(overview, {});
    const convStat = view.stats.find((s) => s.label.includes("Active Conversations"));
    expect(convStat).toBeDefined();
    expect(convStat?.meta).toBe("Avg req/conv —");
  });
});

describe("buildClaudeQuotaRing", () => {
  function accountWithWindow(
    id: string,
    weight: number | { fiveHour: number; weekly: number } | null,
    window: Parameters<typeof createClaudeQuotaWindow>[0],
  ) {
    return createClaudeAccount({
      id,
      name: id,
      quotaWeights: typeof weight === "number" ? { fiveHour: weight, weekly: weight } : weight,
      quota: { observedAt: null, models: [], windows: [createClaudeQuotaWindow(window)] },
    });
  }

  it("pools remaining quota in Pro units weighted by plan", () => {
    const ring = buildClaudeQuotaRing(
      [
        accountWithWindow("pro", 1, { name: "seven_day", utilization: 50 }),
        accountWithWindow("max5", 5, { name: "seven_day", utilization: 20 }),
      ],
      "seven_day",
      new Map([["max5", "#123456"]]),
    );

    expect(ring.total).toBe(6);
    expect(ring.remaining).toBeCloseTo(4.5);
    expect(ring.items.map((item) => [item.accountId, item.value, item.remainingPercent, item.color])).toEqual([
      ["pro", 0.5, 50, undefined],
      ["max5", 4, 80, "#123456"],
    ]);
    expect(ring.planUnknown).toEqual([]);
    expect(ring.quotaUnknown).toEqual([]);
  });

  it("weights Ultra by the window being pooled", () => {
    const ultra = { fiveHour: 20, weekly: 10 };
    const weekly = buildClaudeQuotaRing([accountWithWindow("ultra", ultra, { name: "seven_day", utilization: 0 })], "seven_day");
    const fiveHour = buildClaudeQuotaRing([accountWithWindow("ultra", ultra, { name: "five_hour", utilization: 0 })], "five_hour");

    expect(weekly.total).toBe(10);
    expect(fiveHour.total).toBe(20);
  });

  it("excludes accounts without a plan weight or a fresh window observation", () => {
    const ring = buildClaudeQuotaRing(
      [
        accountWithWindow("pro", 1, { name: "five_hour", utilization: 10 }),
        accountWithWindow("unknown-plan", null, { name: "five_hour", utilization: 10 }),
        accountWithWindow("stale", 5, { name: "five_hour", utilization: 10, freshness: "stale" }),
        accountWithWindow("no-utilization", 5, { name: "five_hour", utilization: null }),
        accountWithWindow("weekly-only", 20, { name: "seven_day", utilization: 10 }),
      ],
      "five_hour",
    );

    expect(ring.total).toBe(1);
    expect(ring.remaining).toBeCloseTo(0.9);
    expect(ring.items.map((item) => item.accountId)).toEqual(["pro"]);
    expect(ring.planUnknown).toEqual(["unknown-plan"]);
    expect(ring.quotaUnknown).toEqual(["stale", "no-utilization", "weekly-only"]);
  });
});
