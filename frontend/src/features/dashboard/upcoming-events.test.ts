import { describe, expect, it } from "vitest";

import { summarizeEntry, type ProviderSummary } from "@/features/accounts/provider-summary";
import type { QuotaResetAnnouncement } from "@/features/accounts/quota-reset-announcements";
import { summaryContext } from "@/features/accounts/test-utils";
import { createClaudeAccount, createClaudeQuotaWindow } from "@/features/claude/test-fixtures";
import {
  buildUpcomingEvents,
  isEstimate,
  UPCOMING_HORIZON_MS,
  type UpcomingPool,
  type UpcomingSources,
} from "@/features/dashboard/upcoming-events";
import type { WeeklyCreditPace } from "@/features/dashboard/utils";
import { createAccountSummary, createQuotaResetAnnouncement } from "@/test/mocks/factories";

const NOW = Date.parse("2026-11-07T12:15:00Z");
const inHours = (hours: number) => new Date(NOW + hours * 3_600_000).toISOString();

function codex(id: string, overrides: Parameters<typeof createAccountSummary>[0] = {}): ProviderSummary {
  return summarizeEntry(
    { kind: "codex", account: createAccountSummary({ accountId: id, email: `${id}@example.com`, displayName: id, ...overrides }) },
    summaryContext({ now: NOW }),
  );
}

function pace(overrides: Partial<WeeklyCreditPace> = {}): WeeklyCreditPace {
  return {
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
    resetEvents: [],
    subscriptionEnds: [],
    runwayStatus: "safe",
    ...overrides,
  };
}

function build(sources: Partial<UpcomingSources>) {
  return buildUpcomingEvents({
    summaries: [],
    subscriptionEnds: [],
    announcement: null,
    pools: [],
    now: NOW,
    horizonMs: UPCOMING_HORIZON_MS["24h"],
    ...sources,
  });
}

const codexPool = (overrides: Partial<WeeklyCreditPace>): UpcomingPool => ({ provider: "codex", family: null, pace: pace(overrides) });

/** An announced reset; the listed accounts have already reset. */
function announced(resetsAt: string | null, resetAccountIds: string[] = []): QuotaResetAnnouncement {
  return createQuotaResetAnnouncement({
    resetsAt,
    announcedAt: inHours(-40),
    comment: "Limits reset for everyone",
    state: resetAccountIds.length > 0 ? "rolling" : "upcoming",
    accountsTotal: 4,
    accountsReset: resetAccountIds.length,
    observations: resetAccountIds.map((accountId) => ({
      accountId,
      window: "secondary",
      windowMinutes: 10_080,
      observedAt: inHours(-0.5),
    })),
  });
}

/** An active Codex account whose weekly window is nearly used up and refills after the given hours. */
const lowWeekly = (id: string, hours: number) =>
  codex(id, {
    usage: { primaryRemainingPercent: 50, secondaryRemainingPercent: 5, monthlyRemainingPercent: null },
    resetAtPrimary: inHours(1),
    resetAtSecondary: inHours(hours),
  });

describe("buildUpcomingEvents", () => {
  it("shows an announced reset as one row in place of the later rows of accounts waiting for it", () => {
    const limited = codex("limited", {
      status: "rate_limited",
      usage: { primaryRemainingPercent: 40, secondaryRemainingPercent: 0, monthlyRemainingPercent: null },
      resetAtSecondary: inHours(20),
    });
    const early = lowWeekly("early", 3);
    const late = lowWeekly("late", 9);
    const done = lowWeekly("done", 9);
    const announcement = announced(inHours(6), ["done"]);

    const events = build({
      summaries: [limited, early, late, done],
      announcement,
      pools: [codexPool({ announcedReset: { at: inHours(6), creditsReturned: 40_000, unusedCredits: 8_000 } })],
    });

    expect(events.map((row) => [row.kind, row.accounts.map((account) => account.id)])).toEqual([
      ["refill", ["early"]],
      ["announcedReset", []],
      ["refill", ["done"]],
    ]);
    expect(events[1]).toMatchObject({
      at: Date.parse(inHours(6)),
      announcement,
      amount: { value: 40_000, unit: "credits" },
      poolPercent: 50,
      unused: { value: 8_000, unit: "credits" },
    });
    expect(isEstimate(events[1], NOW)).toBe(true);
  });

  it("keeps an announced reset that has passed until it closes, with the accounts' own rows back", () => {
    const late = lowWeekly("late", 9);

    const events = build({ summaries: [late], announcement: announced(inHours(-30)) });

    expect(events.map((row) => row.kind)).toEqual(["announcedReset", "refill"]);
    expect(events[0]).toMatchObject({ at: Date.parse(inHours(-30)), amount: null, unused: null });
    expect(isEstimate(events[0], NOW)).toBe(false);
  });

  it("leaves out an announced reset beyond the horizon", () => {
    expect(build({ announcement: announced(inHours(30)) })).toEqual([]);
  });

  it("keeps a reset announced without a time at the time of its post, with every account's own rows", () => {
    const late = lowWeekly("late", 9);

    const events = build({ summaries: [late], announcement: announced(null) });

    expect(events.map((row) => row.kind)).toEqual(["announcedReset", "refill"]);
    expect(events[0]).toMatchObject({ at: Date.parse(inHours(-40)), amount: null });
    expect(isEstimate(events[0], NOW)).toBe(false);
  });

  it("moves a confirmed reset to its confirmation and counts what the waiting accounts still get back", () => {
    const waiting = codex("waiting", { resetAtSecondary: inHours(50) });
    const done = codex("done", { resetAtSecondary: inHours(167) });
    const announcement = { ...announced(inHours(-3), ["done"]), confirmedAt: inHours(-2) };

    const events = build({
      summaries: [waiting, done],
      announcement,
      pools: [
        codexPool({
          resetEvents: [
            { at: inHours(50), creditsReturned: 12_000 },
            { at: inHours(167), creditsReturned: 900 },
          ],
        }),
      ],
      horizonMs: UPCOMING_HORIZON_MS["7d"],
    });

    const row = events.find((event) => event.kind === "announcedReset");
    expect(row).toMatchObject({ at: Date.parse(inHours(-2)), amount: { value: 12_000, unit: "credits" }, poolPercent: null });
  });

  it("gives a limited account's return the credits its weekly reset returns", () => {
    const limited = codex("plus-2", {
      status: "rate_limited",
      usage: { primaryRemainingPercent: 40, secondaryRemainingPercent: 0, monthlyRemainingPercent: null },
      resetAtSecondary: inHours(8.6),
    });
    const events = build({
      summaries: [limited],
      pools: [codexPool({ resetEvents: [{ at: inHours(8.6), creditsReturned: 36_800 }] })],
    });

    expect(events).toHaveLength(1);
    expect(events[0]).toMatchObject({
      kind: "back",
      window: "Weekly",
      accounts: [limited],
      amount: { value: 36_800, unit: "credits" },
      poolPercent: 46,
    });
  });

  it("puts accounts coming back at the same moment on one row", () => {
    const at = inHours(2);
    const accounts = ["a", "b", "c"].map((id) =>
      codex(id, {
        status: "rate_limited",
        usage: { primaryRemainingPercent: 0, secondaryRemainingPercent: 50, monthlyRemainingPercent: null },
        resetAtPrimary: at,
      }),
    );

    const events = build({ summaries: accounts });

    expect(events).toHaveLength(1);
    expect(events[0]).toMatchObject({ kind: "back", window: "5h" });
    expect(events[0].accounts.map((summary) => summary.id)).toEqual(["a", "b", "c"]);
  });

  it("names the account of a pool reset and leaves out barely used and well-filled windows", () => {
    const low = codex("low", {
      usage: { primaryRemainingPercent: 60, secondaryRemainingPercent: 12, monthlyRemainingPercent: null },
      resetAtPrimary: inHours(1),
      resetAtSecondary: inHours(5),
    });
    const fresh = codex("fresh", {
      usage: { primaryRemainingPercent: 90, secondaryRemainingPercent: 85, monthlyRemainingPercent: null },
      resetAtPrimary: inHours(3),
      resetAtSecondary: inHours(6),
    });
    const events = build({
      summaries: [low, fresh],
      pools: [
        codexPool({
          resetEvents: [
            { at: inHours(5), creditsReturned: 22_000 },
            { at: inHours(6), creditsReturned: 3_750 },
          ],
        }),
      ],
    });

    expect(events.map((event) => [event.kind, event.accounts.map((summary) => summary.id), event.window])).toEqual([
      ["reset", ["low"], "Weekly"],
    ]);
  });

  it("lists low windows of active accounts refilling, in time order", () => {
    const claude = summarizeEntry(
      {
        kind: "claude",
        account: createClaudeAccount({
          quota: {
            observedAt: null,
            models: [],
            windows: [
              createClaudeQuotaWindow({ name: "five_hour", utilization: 98, resetsAt: inHours(0.4) }),
              createClaudeQuotaWindow({ name: "seven_day", utilization: 50, resetsAt: inHours(10.75) }),
            ],
          },
        }),
      },
      summaryContext({ now: NOW }),
    );
    const paused = codex("paused", {
      status: "paused",
      usage: { primaryRemainingPercent: 5, secondaryRemainingPercent: 50, monthlyRemainingPercent: null },
      resetAtPrimary: inHours(0.2),
    });

    const active = codex("active", {
      usage: { primaryRemainingPercent: 5, secondaryRemainingPercent: 50, monthlyRemainingPercent: null },
      resetAtPrimary: inHours(0.3),
    });
    const events = build({ summaries: [paused, active, claude] });

    expect(events).toHaveLength(1);
    expect(events[0]).toMatchObject({ kind: "refill", provider: "claude", window: "5h", percentLeft: 2 });
    expect(events[0].at).toBe(Date.parse(inHours(0.4)));
  });

  it("marks run-outs and lapses at their estimated moment and drops those past the horizon", () => {
    const events = build({
      pools: [
        { provider: "claude", family: null, pace: pace({ unit: "pro_units", runwayStatus: "runs_dry", depletionEtaHours: 5 }) },
        codexPool({ runwayStatus: "lapses", lapsingCredits: 12_000, lapseInHours: 9 }),
        { provider: "antigravity", family: "gemini", pace: pace({ runwayStatus: "runs_dry", depletionEtaHours: 30 }) },
      ],
    });

    expect(events.map((event) => [event.kind, event.provider, (event.at - NOW) / 3_600_000])).toEqual([
      ["runsDry", "claude", 5],
      ["lapse", "codex", 9],
    ]);
    expect(events[1].amount).toEqual({ value: 12_000, unit: "credits" });
  });

  it("replaces an account's own weekly reset by the expiring reset redeemed before it", () => {
    const alpha = lowWeekly("alpha", 109);
    const beta = lowWeekly("beta", 109);
    const events = build({
      summaries: [alpha, beta],
      pools: [
        codexPool({
          resetEvents: [
            { at: inHours(93), creditsReturned: 40_000, automaticAccountId: "alpha", unusedCredits: 6_000 },
            { at: inHours(109), creditsReturned: 38_000 },
          ],
        }),
      ],
      horizonMs: UPCOMING_HORIZON_MS["7d"],
    });

    expect(events.map((row) => [row.kind, row.accounts.map((account) => account.id)])).toEqual([
      ["automaticReset", ["alpha"]],
      ["reset", ["beta"]],
    ]);
    expect(events[0]).toMatchObject({
      at: Date.parse(inHours(93)),
      amount: { value: 40_000, unit: "credits" },
      poolPercent: 50,
      unused: { value: 6_000, unit: "credits" },
    });
  });

  it("lists subscription ends with the weekly credits they remove", () => {
    const ending = codex("ending");
    const events = build({
      summaries: [ending],
      subscriptionEnds: [{ accountId: "ending", modelSourceId: null, endsAt: inHours(70) }],
      pools: [codexPool({ subscriptionEnds: [{ at: inHours(70), weeklyCredits: 7_560 }] })],
      horizonMs: UPCOMING_HORIZON_MS["7d"],
    });

    expect(events).toEqual([
      expect.objectContaining({ kind: "subscriptionEnd", accounts: [ending], amount: { value: 7_560, unit: "credits" } }),
    ]);
    expect(build({ summaries: [ending], subscriptionEnds: [{ accountId: "ending", modelSourceId: null, endsAt: inHours(70) }] })).toEqual([]);
  });
});
