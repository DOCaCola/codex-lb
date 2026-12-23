import { describe, expect, it } from "vitest";

import {
  buildProviderGroups,
  filterGroups,
  linearPacePercent,
  matchesSearch,
  summarizeEntry,
  summarizeSources,
  type ProviderSummary,
} from "@/features/accounts/provider-summary";
import type { QuotaResetAnnouncement } from "@/features/accounts/quota-reset-announcements";
import { providerSources, summaryContext } from "@/features/accounts/test-utils";
import { createAntigravityAccount } from "@/features/antigravity/test-fixtures";
import { createClaudeAccount } from "@/features/claude/test-fixtures";
import { createOpenRouterAccount } from "@/features/openrouter/test-fixtures";
import { createAccountSummary, createModelSource, createQuotaResetAnnouncement } from "@/test/mocks/factories";

const NOW = Date.parse("2026-01-01T12:00:00Z");
const inHours = (hours: number) => new Date(NOW + hours * 3_600_000).toISOString();

function codex(overrides: Parameters<typeof createAccountSummary>[0] = {}, quotaDisplay: "both" | "weekly" | "5h" = "both"): ProviderSummary {
  return summarizeEntry({ kind: "codex", account: createAccountSummary(overrides) }, summaryContext({ now: NOW, quotaDisplay }));
}

describe("provider summaries", () => {
  it("groups accounts by provider in display order and leaves out empty providers", () => {
    const groups = buildProviderGroups(
      providerSources({
        modelSources: [createModelSource()],
        openRouterAccounts: [createOpenRouterAccount()],
        claudeAccounts: [createClaudeAccount()],
        accounts: [createAccountSummary()],
      }),
      "name_asc",
      summaryContext({ now: NOW }),
    );
    expect(groups.map((group) => group.kind)).toEqual(["codex", "claude", "openrouter", "openai_compatible"]);
  });

  it("sorts each group by the selected mode", () => {
    const groups = buildProviderGroups(
      providerSources({
        claudeAccounts: [createClaudeAccount({ id: "a", name: "Alpha" }), createClaudeAccount({ id: "z", name: "Zulu" })],
      }),
      "name_desc",
      summaryContext({ now: NOW }),
    );
    expect(groups[0].summaries.map((summary) => summary.name)).toEqual(["Zulu", "Alpha"]);
  });

  it("sorts non-Codex groups by upcoming subscription end, undated last", () => {
    const groups = buildProviderGroups(
      providerSources({
        claudeAccounts: [
          createClaudeAccount({ id: "none", name: "None" }),
          createClaudeAccount({ id: "late", name: "Late" }),
          createClaudeAccount({ id: "soon", name: "Soon" }),
        ],
      }),
      "subscription_end_soonest",
      summaryContext({
        now: NOW,
        subscriptionEnds: [
          { accountId: null, modelSourceId: "late", endsAt: inHours(200) },
          { accountId: null, modelSourceId: "soon", endsAt: inHours(10) },
        ],
      }),
    );
    expect(groups[0].summaries.map((summary) => summary.name)).toEqual(["Soon", "Late", "None"]);
  });

  it("keeps each provider's source order when summarising without a sort", () => {
    const summaries = summarizeSources(
      providerSources({
        claudeAccounts: [createClaudeAccount({ id: "z", name: "Zulu" }), createClaudeAccount({ id: "a", name: "Alpha" })],
        accounts: [
          createAccountSummary({ accountId: "pro", displayName: "Pro", availableResetCredits: 0 }),
          createAccountSummary({ accountId: "plus", displayName: "Plus", availableResetCredits: 3 }),
        ],
      }),
      summaryContext({ now: NOW }),
    );
    expect(summaries.map((summary) => summary.id)).toEqual(["pro", "plus", "z", "a"]);
  });

  it("names Codex Pro tiers as the Codex client does and finds them by either name", () => {
    expect(["prolite", "pro", "promax"].map((planType) => codex({ planType }).plan)).toEqual(["Pro 100", "Pro 200", "Pro 500"]);
    const proMax = codex({ planType: "promax" });
    expect(matchesSearch(proMax, "pro 500")).toBe(true);
    expect(matchesSearch(proMax, "promax")).toBe(true);
    expect(matchesSearch(codex({ planType: "pro" }), "pro 500")).toBe(false);
  });

  it("shows the weekly and 5-hour Codex windows by the quota preference", () => {
    expect(codex().limits.map((limit) => limit.key)).toEqual(["weekly", "5h"]);
    expect(codex({}, "weekly").limits.map((limit) => limit.key)).toEqual(["weekly"]);
    expect(codex({}, "5h").limits.map((limit) => limit.key)).toEqual(["5h"]);
  });

  it("shows only the windows a Codex plan has", () => {
    const weeklyOnly = codex({ windowMinutesPrimary: null, resetAtPrimary: null, usage: { primaryRemainingPercent: null, secondaryRemainingPercent: 40, monthlyRemainingPercent: null } });
    expect(weeklyOnly.limits.map((limit) => limit.key)).toEqual(["weekly"]);
    const monthlyOnly = codex({
      windowMinutesPrimary: null,
      windowMinutesSecondary: null,
      resetAtPrimary: null,
      resetAtSecondary: null,
      windowMinutesMonthly: 43_200,
      resetAtMonthly: inHours(240),
      usage: { primaryRemainingPercent: null, secondaryRemainingPercent: null, monthlyRemainingPercent: 30 },
    });
    expect(monthlyOnly.limits.map((limit) => [limit.key, limit.value])).toEqual([["monthly", "30%"]]);
  });

  it("marks the even pace of the weekly window", () => {
    expect(linearPacePercent(inHours(84), 10_080, NOW)).toBe(50);
    expect(linearPacePercent(null, 10_080, NOW)).toBeNull();
    const weekly = codex({ resetAtSecondary: inHours(84) }).limits.find((limit) => limit.key === "weekly");
    expect(weekly?.pacePercent).toBe(50);
  });

  it("ends the weekly plan at an automatic reset that comes first", () => {
    // The week began 84 hours ago; its plan ends in 30 hours instead of 84.
    expect(linearPacePercent(inHours(84), 10_080, NOW, [inHours(30)])).toBeCloseTo((30 / 114) * 100, 5);
    expect(linearPacePercent(inHours(84), 10_080, NOW, [inHours(100), inHours(-1), null])).toBe(50);
    const weekly = codex({ resetAtSecondary: inHours(84), automaticResetAt: inHours(30) }).limits.find((limit) => limit.key === "weekly");
    expect(weekly?.pacePercent).toBeCloseTo((30 / 114) * 100, 5);
    expect(weekly?.resetAt).toBe(inHours(84));
  });

  describe("announced reset", () => {
    const announcement = (resetsAt: string | null, resetAccountIds: string[] = []): QuotaResetAnnouncement =>
      createQuotaResetAnnouncement({
        resetsAt,
        accountsTotal: 2,
        accountsReset: resetAccountIds.length,
        observations: resetAccountIds.map((accountId) => ({ accountId, window: "secondary", windowMinutes: 10_080, observedAt: inHours(-1) })),
      });
    const limits = (entry: QuotaResetAnnouncement, status: "active" | "deactivated" = "active") =>
      summarizeEntry(
        {
          kind: "codex",
          account: createAccountSummary({ accountId: "acc", status, resetAtPrimary: inHours(2), resetAtSecondary: inHours(84) }),
        },
        summaryContext({ now: NOW, announcement: entry }),
      ).limits;
    const announcedOf = (entry: QuotaResetAnnouncement, key: string) => limits(entry).find((limit) => limit.key === key)?.announced;

    it("marks the limits it resets before their own reset and ends the weekly plan at it", () => {
      const ahead = announcement(inHours(30));

      expect(announcedOf(ahead, "weekly")).toEqual({ state: "ahead", at: inHours(30) });
      expect(announcedOf(ahead, "5h")).toBeNull();
      // The week began 84 hours ago and its plan now ends in 30 hours.
      expect(limits(ahead).find((limit) => limit.key === "weekly")?.pacePercent).toBeCloseTo((30 / 114) * 100, 5);
    });

    it("keeps the weekly limit marked once the time has passed, back on its own plan", () => {
      const passed = announcement(inHours(-1));

      expect(announcedOf(passed, "weekly")).toEqual({ state: "passed", at: inHours(-1) });
      expect(announcedOf(passed, "5h")).toBeNull();
      expect(limits(passed).find((limit) => limit.key === "weekly")?.pacePercent).toBe(50);
    });

    it("marks the weekly limit of a reset announced without a time, on its own plan", () => {
      const open = announcement(null);

      expect(announcedOf(open, "weekly")).toEqual({ state: "open" });
      expect(announcedOf(open, "5h")).toBeNull();
      expect(limits(open).find((limit) => limit.key === "weekly")?.pacePercent).toBe(50);
    });

    it("expects the reset at any moment once other accounts have it or the provider confirmed it", () => {
      expect(announcedOf(announcement(null, ["other"]), "weekly")).toEqual({ state: "rolling" });
      expect(announcedOf(announcement(inHours(-1), ["other"]), "weekly")).toEqual({ state: "rolling" });
      expect(announcedOf(announcement(inHours(30), ["other"]), "weekly")).toEqual({ state: "rolling" });
      expect(announcedOf(announcement(inHours(1)), "5h")).toBeNull();

      const confirmed = { ...announcement(inHours(30)), confirmedAt: inHours(-2) };
      expect(announcedOf(confirmed, "weekly")).toEqual({ state: "confirmed", at: inHours(-2) });
      expect(announcedOf(confirmed, "5h")).toBeNull();
    });

    it("leaves accounts that have reset, or cannot be observed, unmarked", () => {
      expect(announcedOf(announcement(inHours(30), ["acc"]), "weekly")).toBeNull();
      expect(limits(announcement(inHours(30)), "deactivated").every((limit) => limit.announced === null)).toBe(true);
    });
  });

  it("explains why an account needs attention", () => {
    expect(codex({ status: "paused" }).notice).toEqual({ tone: "off", text: "Paused", label: "Paused", until: null });
    expect(codex({ status: "reauth_required" }).notice).toEqual({ tone: "bad", text: "Sign in again", label: "Sign in again", until: null });
    const base = createClaudeAccount();
    const refused = summarizeEntry(
      { kind: "claude", account: createClaudeAccount({ state: { ...base.state, oauth_refused_at: inHours(-1) } }) },
      summaryContext({ now: NOW }),
    );
    expect(refused.status).toBe("deactivated");
    expect(refused.notice).toEqual({ tone: "bad", text: "Subscription inactive", label: "Subscription inactive", until: null });
    const drained = codex({
      status: "quota_exceeded",
      resetAtSecondary: inHours(30),
      usage: { primaryRemainingPercent: 50, secondaryRemainingPercent: 0, monthlyRemainingPercent: null },
    });
    expect(drained.tone).toBe("bad");
    expect(drained.notice?.text).toMatch(/^Weekly limit · back in /);
    expect(drained.notice?.label).toBe("Weekly limit · back");
    expect(drained.notice?.until).toEqual({ at: inHours(30), kind: "cooldown" });
    expect(drained.routingPolicy).toBe("normal");
    expect(codex({ status: "deactivated" }).routingPolicy).toBeNull();
  });

  it("reports the share a usage limit keeps back, never more than what is left", () => {
    const reservedOf = (secondaryRemainingPercent: number, effectiveLimitSecondary: number | null) =>
      codex({ effectiveLimitSecondary, usage: { primaryRemainingPercent: 82, secondaryRemainingPercent, monthlyRemainingPercent: null } })
        .limits.map((limit) => limit.reservedPercent);
    expect(reservedOf(46, 80)).toEqual([20, 0]);
    expect(reservedOf(12, 80)).toEqual([12, 0]);
    expect(reservedOf(46, null)).toEqual([0, 0]);
  });

  it("says when an account at its usage limit serves again, or that its usage is unknown", () => {
    const reached = codex({
      usageLimitState: "reached",
      effectiveLimitPrimary: 80,
      effectiveLimitSecondary: 80,
      resetAtPrimary: inHours(2),
      resetAtSecondary: inHours(30),
      usage: { primaryRemainingPercent: 82, secondaryRemainingPercent: 15, monthlyRemainingPercent: null },
    });
    expect(reached.displayStatus).toBe("limitReached");
    expect(reached.tone).toBe("warn");
    expect(reached.notice).toMatchObject({ tone: "warn", label: "Reserve reached · back", until: { at: inHours(30), kind: "cooldown" } });
    expect(codex({ usageLimitState: "data_unavailable" }).notice?.text).toBe("Usage unavailable");
    expect(codex({ usageLimitState: "available" }).notice).toBeNull();
    expect(codex({ status: "paused", usageLimitState: "reached" }).notice?.text).toBe("Paused");
  });

  describe("subscription end notice", () => {
    const endingIn = (hours: number, overrides: Parameters<typeof createAccountSummary>[0] = {}) =>
      summarizeEntry(
        { kind: "codex", account: createAccountSummary(overrides) },
        summaryContext({ now: NOW, subscriptionEnds: [{ accountId: "acc_primary", modelSourceId: null, endsAt: inHours(hours) }] }),
      ).notice;

    it("shows an end inside the running weekly cycle", () => {
      expect(endingIn(100, { resetAtSecondary: inHours(120) })).toEqual({
        tone: "warn",
        text: expect.stringMatching(/^Subscription ends /),
        label: "Subscription ends",
        until: { at: inHours(100), kind: "expiry" },
      });
    });

    it("hides an end after the weekly reset until three days before it", () => {
      expect(endingIn(100, { resetAtSecondary: inHours(24) })).toBeNull();
      expect(endingIn(72, { resetAtSecondary: inHours(24) })?.until).toEqual({ at: inHours(72), kind: "expiry" });
    });

    it("uses only the three-day lead without a weekly or monthly window", () => {
      const fiveHourOnly = { resetAtSecondary: null, windowMinutesSecondary: null, usage: { primaryRemainingPercent: 50, secondaryRemainingPercent: null, monthlyRemainingPercent: null } };
      expect(endingIn(100, fiveHourOnly)).toBeNull();
      expect(endingIn(48, fiveHourOnly)?.label).toBe("Subscription ends");
    });

    it("follows the monthly cycle of monthly-only accounts", () => {
      const monthly = {
        resetAtPrimary: null,
        resetAtSecondary: null,
        resetAtMonthly: inHours(24 * 20),
        windowMinutesPrimary: null,
        windowMinutesSecondary: null,
        windowMinutesMonthly: 43_200,
        usage: { primaryRemainingPercent: null, secondaryRemainingPercent: null, monthlyRemainingPercent: 60 },
      };
      expect(endingIn(24 * 10, monthly)?.label).toBe("Subscription ends");
      expect(endingIn(24 * 25, monthly)).toBeNull();
    });
  });

  it("filters by attention and pause state and searches across providers", () => {
    const groups = buildProviderGroups(
      providerSources({
        accounts: [createAccountSummary({ status: "rate_limited" })],
        claudeAccounts: [createClaudeAccount({ isEnabled: false })],
        antigravityAccounts: [createAntigravityAccount({ email: "gemini@example.com" })],
        modelSources: [createModelSource()],
      }),
      "name_asc",
      summaryContext({ now: NOW }),
    );
    const kinds = (filtered: typeof groups) => filtered.map((group) => group.kind);
    expect(kinds(filterGroups(groups, "attention", ""))).toEqual(["codex"]);
    expect(kinds(filterGroups(groups, "paused", ""))).toEqual(["claude"]);
    expect(kinds(filterGroups(groups, "all", "gemini@"))).toEqual(["antigravity"]);
    expect(kinds(filterGroups(groups, "all", "localhost:8000"))).toEqual(["openai_compatible"]);
    expect(filterGroups(groups, "all", "nothing matches")).toEqual([]);
  });
});
