import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { QuotaResetAnnouncement } from "@/features/accounts/quota-reset-announcements";
import { WeeklyCreditsPaceCard } from "@/features/dashboard/components/weekly-credits-pace-card";
import type { WeeklyCreditPace } from "@/features/dashboard/utils";
import { createQuotaResetAnnouncement } from "@/test/mocks/factories";

const BASE_PACE: WeeklyCreditPace = {
  unit: "credits",
  totalFullCredits: 1_000_000,
  totalActualRemainingCredits: 500_000,
  totalExpectedRemainingCredits: 860_000,
  actualUsedPercent: 50,
  scheduledUsedPercent: 14,
  deltaPercent: 36,
  scheduleGapCredits: 360_000,
  smoothedDeltaPercent: 24,
  smoothedScheduleGapCredits: 240_000,
  paceGapSmoothingMinutes: 30,
  overPlanCredits: 360_000,
  projectedShortfallCredits: 360_000,
  pauseForBreakEvenHours: 60.5,
  paceMultiplier: 50 / 14,
  throttleToPercent: 28,
  reduceByPercent: 72,
  proAccountEquivalentToCoverOverPlan: 360_000 / 50_400,
  proAccountsToCoverOverPlan: 8,
  projectedDepletionHours: 8,
  projectedMinimumRemainingCredits: 0,
  forecastBurnRateCreditsPerHour: 12_000,
  scheduledBurnRateCreditsPerHour: 3_000,
  status: "danger",
  accountCount: 2,
  staleAccountCount: 0,
  inactiveAccountCount: 0,
  confidence: "high",
};

describe("WeeklyCreditsPaceCard", () => {
  it("renders weekly pace percentages and separates schedule gap from forecast shortfall", () => {
    render(<WeeklyCreditsPaceCard subtitle="Codex · credits" pace={BASE_PACE} />);

    expect(screen.getByText("Weekly pace")).toBeInTheDocument();
    expect(screen.queryByText("2 accounts with weekly timing")).not.toBeInTheDocument();
    expect(screen.getByText("Used now")).toBeInTheDocument();
    expect(screen.getByText("Scheduled by now")).toBeInTheDocument();
    expect(screen.getByText("Pace gap")).toBeInTheDocument();
    expect(screen.getByText("50%")).toBeInTheDocument();
    expect(screen.getByText("14%")).toBeInTheDocument();
    expect(screen.getByText("24% over planned usage")).toBeInTheDocument();
    expect(screen.queryByText("Recommendations")).not.toBeInTheDocument();
    expect(screen.queryByText(/until reset/)).not.toBeInTheDocument();
    expect(screen.queryByText(/weekly-credit load/)).not.toBeInTheDocument();
    expect(screen.getByText("240K credits over planned usage over 30m")).toBeInTheDocument();
    expect(screen.getByText("360K credits projected short before reset")).toBeInTheDocument();
    expect(screen.queryByText("500K")).not.toBeInTheDocument();
    expect(screen.getByText("Schedule marker")).toBeInTheDocument();
  });

  it("reports usage below the schedule", () => {
    render(
      <WeeklyCreditsPaceCard
        subtitle="Codex · credits"
        pace={{
          ...BASE_PACE,
          deltaPercent: -8,
          scheduleGapCredits: 0,
          smoothedDeltaPercent: -8,
          smoothedScheduleGapCredits: 0,
          overPlanCredits: 0,
          projectedShortfallCredits: 0,
          pauseForBreakEvenHours: null,
          paceMultiplier: null,
          throttleToPercent: null,
          reduceByPercent: null,
          proAccountEquivalentToCoverOverPlan: null,
          proAccountsToCoverOverPlan: null,
          projectedMinimumRemainingCredits: 80_000,
          forecastBurnRateCreditsPerHour: 0,
          status: "behind",
        }}
      />,
    );

    expect(screen.getByText("8% below planned usage")).toBeInTheDocument();
    expect(screen.queryByText("80K credits projected low-water mark")).not.toBeInTheDocument();
  });

  it("reports a current schedule gap when the recent forecast is safe", () => {
    render(
      <WeeklyCreditsPaceCard
        subtitle="Codex · credits"
        pace={{
          ...BASE_PACE,
          scheduleGapCredits: 3_096,
          smoothedDeltaPercent: 36,
          smoothedScheduleGapCredits: 3_096,
          paceGapSmoothingMinutes: 0,
          overPlanCredits: 3_096,
          projectedShortfallCredits: 0,
          pauseForBreakEvenHours: null,
          paceMultiplier: 0,
          throttleToPercent: null,
          reduceByPercent: null,
          proAccountEquivalentToCoverOverPlan: 3_096 / 50_400,
          proAccountsToCoverOverPlan: 1,
          forecastBurnRateCreditsPerHour: 0,
          scheduledBurnRateCreditsPerHour: 1_032,
          status: "ahead",
        }}
      />,
    );

    expect(screen.queryByText(/Pro weekly pool/)).not.toBeInTheDocument();
    expect(screen.getByText("36% over planned usage")).toBeInTheDocument();
    expect(screen.getByText("3.1K credits over planned usage now")).toBeInTheDocument();
    expect(screen.getByText("No weekly shortfall projected at recent pace")).toBeInTheDocument();
  });

  it("keeps a danger label when recent burn projects a shortfall below schedule", () => {
    render(
      <WeeklyCreditsPaceCard
        subtitle="Codex · credits"
        pace={{
          ...BASE_PACE,
          deltaPercent: -5,
          scheduleGapCredits: 0,
          smoothedDeltaPercent: -5,
          smoothedScheduleGapCredits: 0,
          overPlanCredits: 0,
          projectedShortfallCredits: 42_000,
          status: "danger",
        }}
      />,
    );

    expect(screen.getByText("Recent burn shortfall")).toBeInTheDocument();
    expect(screen.queryByText("5% below planned usage")).not.toBeInTheDocument();
    expect(screen.getByText("42K credits projected short before reset")).toBeInTheDocument();
  });

  it("does not render fake pace when data is unavailable", () => {
    const { container } = render(<WeeklyCreditsPaceCard subtitle="Codex · credits" pace={null} />);

    expect(container).toBeEmptyDOMElement();
  });

  it("falls back to the legacy layout when runwayStatus is absent (old backend)", () => {
    render(<WeeklyCreditsPaceCard subtitle="Codex · credits" pace={BASE_PACE} />);

    expect(screen.getByText("Used now")).toBeInTheDocument();
    expect(screen.getByText("Scheduled by now")).toBeInTheDocument();
    expect(screen.queryByTestId("weekly-runway-verdict")).not.toBeInTheDocument();
    expect(screen.queryByTestId("runway-timeline")).not.toBeInTheDocument();
  });
});

const RUNWAY_PACE: WeeklyCreditPace = {
  ...BASE_PACE,
  actualUsedPercent: 58,
  scheduledUsedPercent: 40,
  deltaPercent: 18,
  scheduleGapCredits: 0,
  smoothedDeltaPercent: 18,
  smoothedScheduleGapCredits: 0,
  overPlanCredits: 0,
  projectedShortfallCredits: 0,
  pauseForBreakEvenHours: null,
  paceMultiplier: null,
  throttleToPercent: null,
  reduceByPercent: null,
  proAccountEquivalentToCoverOverPlan: null,
  proAccountsToCoverOverPlan: null,
  status: "on_track",
  runwayStatus: "safe",
  headroomPercent: 42,
  headroomCredits: 420_000,
  burnRateRecentCreditsPerHour: 6_000,
  depletionEtaHours: 70,
  nextReliefInHours: 26,
  nextReliefCredits: 100_800,
  resetEvents: [
    { at: new Date(Date.now() + 26 * 3_600_000).toISOString(), creditsReturned: 100_800 },
    { at: new Date(Date.now() + 50 * 3_600_000).toISOString(), creditsReturned: 50_400 },
  ],
  saturatedAccountCount: 0,
  addProAccounts: null,
};

describe("WeeklyCreditsPaceCard runway layout", () => {
  it("shows the announced reset beside the verdict in each phase", () => {
    const observation = { accountId: "a", window: "secondary", windowMinutes: 10_080, observedAt: new Date().toISOString() };
    const chip = (announcement: Partial<QuotaResetAnnouncement>) => {
      const view = render(
        <WeeklyCreditsPaceCard subtitle="Codex · credits" pace={RUNWAY_PACE} announcement={createQuotaResetAnnouncement(announcement)} />,
      );
      const element = screen.getByTestId("weekly-pace-announcement");
      const result = [element.getAttribute("data-announced"), element.textContent];
      view.unmount();
      return result;
    };

    expect(chip({ resetsAt: null })).toEqual(["open", "time open"]);
    const ahead = new Date(Date.now() + 3_600_000).toISOString();
    expect(chip({ resetsAt: ahead })).toEqual(["upcoming", expect.stringMatching(/^~\S+ \d\d:\d\d/)]);
    expect(chip({ resetsAt: new Date(Date.now() - 3_600_000).toISOString() })).toEqual(["overdue", "overdue"]);
    expect(chip({ resetsAt: ahead, accountsReset: 1, observations: [observation] })).toEqual(["rolling", "1 of 3 reset"]);
    expect(chip({ resetsAt: ahead, accountsReset: 2, confirmedAt: new Date().toISOString() })).toEqual(["confirmed", "confirmed · 2 of 3"]);
  });

  it("has no announcement chip without an announcement", () => {
    render(<WeeklyCreditsPaceCard subtitle="Codex · credits" pace={RUNWAY_PACE} />);

    expect(screen.queryByTestId("weekly-pace-announcement")).not.toBeInTheDocument();
  });

  it("paints the full runway content from a single overview payload", () => {
    render(<WeeklyCreditsPaceCard subtitle="Codex · credits" pace={RUNWAY_PACE} />);

    const verdict = screen.getByTestId("weekly-runway-verdict");
    expect(verdict).toHaveTextContent("Safe");
    expect(screen.getByText("Codex · credits")).toBeInTheDocument();
    expect(screen.getByText("42%")).toBeInTheDocument();
    expect(screen.getByText("420K credits left")).toBeInTheDocument();
    expect(screen.getByText("runs out in ~2d 22h")).toBeInTheDocument();
    expect(screen.getByText("next reset in 1d 2h · returns ~100.8K credits")).toBeInTheDocument();
    expect(screen.getByTestId("runway-timeline")).toBeInTheDocument();
    expect(screen.getByTestId("runway-eta-marker")).toBeInTheDocument();
    expect(screen.getAllByTestId("runway-reset-tick")).toHaveLength(2);
    expect(screen.getByText("now")).toBeInTheDocument();
  });

  it("labels Claude amounts in Pro units", () => {
    render(
      <WeeklyCreditsPaceCard
        subtitle="Claude · Pro units"
        pace={{
          ...RUNWAY_PACE,
          unit: "pro_units",
          runwayStatus: "runs_dry",
          headroomCredits: 4.5,
          burnRateRecentCreditsPerHour: 0.125,
          nextReliefCredits: 5,
          resetEvents: [{ at: new Date(Date.now() + 26 * 3_600_000).toISOString(), creditsReturned: 5 }],
          smoothedScheduleGapCredits: 0.25,
          throttleToPercent: null,
          addProAccounts: 3,
        }}
      />,
    );

    expect(screen.getByText("Claude · Pro units")).toBeInTheDocument();
    expect(screen.getByText("4.5 Pro units left")).toBeInTheDocument();
    expect(screen.getByText("at ~0.13/h")).toBeInTheDocument();
    expect(screen.getByTestId("runway-reset-tick").getAttribute("title")).toMatch(/^\+5 Pro units at /);
    expect(screen.getByText("0.25 Pro units over planned usage over 30m")).toBeInTheDocument();
    expect(screen.queryByText(/Pro-equivalent/)).not.toBeInTheDocument();
  });

  it("names an expiring reset redeemed automatically on its tick", () => {
    render(
      <WeeklyCreditsPaceCard
        subtitle="Codex · credits"
        pace={{
          ...RUNWAY_PACE,
          resetEvents: [
            { at: new Date(Date.now() + 26 * 3_600_000).toISOString(), creditsReturned: 5_000, automaticAccountId: "a", unusedCredits: 2_000 },
          ],
        }}
      />,
    );

    expect(screen.getByTestId("runway-reset-tick").getAttribute("title")).toMatch(
      /^\+5K credits at .* · expiring reset redeemed automatically · ~2K credits unused before$/,
    );
  });

  it("marks an announced reset on the runway and names it as the next relief", () => {
    render(
      <WeeklyCreditsPaceCard
        subtitle="Codex · credits"
        pace={{
          ...RUNWAY_PACE,
          nextReliefInHours: 20,
          nextReliefCredits: 300_000,
          resetEvents: [],
          announcedReset: {
            at: new Date(Date.now() + 20 * 3_600_000).toISOString(),
            creditsReturned: 300_000,
            unusedCredits: 50_000,
          },
        }}
      />,
    );

    expect(screen.getByTestId("runway-announced-reset-tick").getAttribute("title")).toMatch(
      /^Announced reset around .+ · \+300K credits · ~50K credits unused before$/,
    );
    expect(screen.getByTestId("runway-announced-relief")).toHaveTextContent(/^announced reset in ~.+ · returns ~300K credits$/);
    expect(screen.queryByTestId("runway-reset-tick")).not.toBeInTheDocument();
  });

  it("keeps an account's own earlier reset as the next relief", () => {
    render(
      <WeeklyCreditsPaceCard
        subtitle="Codex · credits"
        pace={{
          ...RUNWAY_PACE,
          nextReliefInHours: 6,
          announcedReset: { at: new Date(Date.now() + 20 * 3_600_000).toISOString(), creditsReturned: 300_000, unusedCredits: null },
        }}
      />,
    );

    expect(screen.getByTestId("runway-announced-reset-tick")).toBeInTheDocument();
    expect(screen.queryByTestId("runway-announced-relief")).not.toBeInTheDocument();
  });

  it("renders a neutral verdict badge without warning emphasis when safe", () => {
    render(<WeeklyCreditsPaceCard subtitle="Codex · credits" pace={RUNWAY_PACE} />);

    const verdict = screen.getByTestId("weekly-runway-verdict");
    expect(verdict).toHaveTextContent("Safe");
    expect(verdict.className).toContain("text-muted-foreground");
    expect(verdict.className).not.toContain("amber");
    expect(verdict.className).not.toContain("red");
  });

  it("renders an amber verdict badge when tight", () => {
    render(<WeeklyCreditsPaceCard subtitle="Codex · credits" pace={{ ...RUNWAY_PACE, runwayStatus: "tight" }} />);

    const verdict = screen.getByTestId("weekly-runway-verdict");
    expect(verdict).toHaveTextContent("Tight");
    expect(verdict.className).toContain("amber");
  });

  it("pairs depletion and missed relief times with warning emphasis when runs dry", () => {
    render(
      <WeeklyCreditsPaceCard
        subtitle="Codex · credits"
        pace={{
          ...RUNWAY_PACE,
          runwayStatus: "runs_dry",
          headroomPercent: 8,
          headroomCredits: 48_000,
          depletionEtaHours: 8,
          nextReliefInHours: 26,
        }}
      />,
    );

    const verdict = screen.getByTestId("weekly-runway-verdict");
    expect(verdict).toHaveTextContent("Runs dry");
    expect(verdict.className).toContain("red");
    expect(screen.getByText("relief in 1d 2h — arrives after depletion")).toBeInTheDocument();
    expect(screen.queryByText("next reset in 1d 2h · returns ~100.8K credits")).not.toBeInTheDocument();
    expect(screen.getByText("8.0%")).toBeInTheDocument();
  });

  it("adds the purchased credits accounts are running on to the weekly quota left", () => {
    const pace = { ...RUNWAY_PACE, headroomCredits: 2_800 };
    const { rerender } = render(
      <WeeklyCreditsPaceCard subtitle="Codex · credits" pace={{ ...pace, purchasedCredits: 91_200 }} />,
    );
    expect(screen.getByText("2.8K + 91.2K credits left")).toBeInTheDocument();

    rerender(
      <WeeklyCreditsPaceCard
        subtitle="Codex · credits"
        pace={{ ...pace, purchasedCredits: null, purchasedCreditsUnlimited: true }}
      />,
    );
    expect(screen.getByText("2.8K + Unlimited credits left")).toBeInTheDocument();

    rerender(<WeeklyCreditsPaceCard subtitle="Codex · credits" pace={{ ...pace, purchasedCredits: null }} />);
    expect(screen.getByText("2.8K credits left")).toBeInTheDocument();
  });

  it("recommends no remedies even when the pool runs dry", () => {
    render(
      <WeeklyCreditsPaceCard
        subtitle="Codex · credits"
        pace={{
          ...RUNWAY_PACE,
          runwayStatus: "runs_dry",
          depletionEtaHours: 8,
          throttleToPercent: 28,
          addProAccounts: 2,
        }}
      />,
    );

    expect(screen.queryByText("Recommendations")).not.toBeInTheDocument();
    expect(screen.queryByText(/of current load/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Pro account/)).not.toBeInTheDocument();
  });

  it("compares live usage with the linear schedule", () => {
    render(<WeeklyCreditsPaceCard subtitle="Codex · credits" pace={RUNWAY_PACE} />);

    const row = screen.getByTestId("runway-schedule-row");
    expect(row).toHaveTextContent("Used now58%");
    expect(row).toHaveTextContent("Scheduled by now40%");
    expect(row).toHaveTextContent("18% over planned usage");
    expect(row).toHaveTextContent("Actual");
    expect(row).toHaveTextContent("Schedule marker");
    expect(screen.getByTestId("runway-schedule-marker")).toHaveStyle({ left: "40%" });
    expect(screen.getByTestId("runway-schedule-over")).toHaveStyle({ left: "40%", width: "18%" });
    expect(row).not.toHaveTextContent("over planned usage over");
  });

  it("names the smoothed credit gap when usage runs over schedule", () => {
    render(<WeeklyCreditsPaceCard subtitle="Codex · credits" pace={{ ...RUNWAY_PACE, smoothedScheduleGapCredits: 18_000 }} />);

    expect(screen.getByTestId("runway-schedule-row")).toHaveTextContent("18K credits over planned usage over 30m");
  });

  it("outlines scheduled usage that has not happened yet", () => {
    render(
      <WeeklyCreditsPaceCard
        subtitle="Codex · credits"
        pace={{ ...RUNWAY_PACE, actualUsedPercent: 30, deltaPercent: -10, smoothedDeltaPercent: -10 }}
      />,
    );

    expect(screen.getByText("10% below planned usage")).toBeInTheDocument();
    expect(screen.getByTestId("runway-schedule-under")).toHaveStyle({ left: "30%", width: "10%" });
    expect(screen.queryByTestId("runway-schedule-over")).not.toBeInTheDocument();
  });

  it("reports on pace when the smoothed gap rounds to zero", () => {
    render(
      <WeeklyCreditsPaceCard
        subtitle="Codex · credits"
        pace={{ ...RUNWAY_PACE, actualUsedPercent: 40, deltaPercent: 0, smoothedDeltaPercent: 0.3 }}
      />,
    );

    expect(screen.getByTestId("runway-schedule-row")).toHaveTextContent("On pace");
    expect(screen.queryByTestId("runway-schedule-over")).not.toBeInTheDocument();
    expect(screen.queryByTestId("runway-schedule-under")).not.toBeInTheDocument();
  });

  it("marks subscription ends and states that no reset comes before them", () => {
    render(
      <WeeklyCreditsPaceCard
        subtitle="Codex · credits"
        pace={{
          ...RUNWAY_PACE,
          runwayStatus: "runs_dry",
          depletionEtaHours: 30,
          nextReliefInHours: null,
          nextReliefCredits: 0,
          resetEvents: [],
          subscriptionEnds: [{ at: new Date(Date.now() + 30 * 3_600_000).toISOString(), weeklyCredits: 50_400 }],
        }}
      />,
    );

    expect(screen.getByText("No reset before the subscriptions end.")).toBeInTheDocument();
    expect(screen.queryByTestId("runway-reset-tick")).not.toBeInTheDocument();
    expect(screen.getByTestId("runway-subscription-end-tick").getAttribute("title")).toMatch(
      /^Subscription ends at .+ · −50\.4K credits\/week$/,
    );
  });

  it("states the quota left unspent at the end and the rate that uses it up", () => {
    render(
      <WeeklyCreditsPaceCard
        subtitle="Claude · Pro units"
        pace={{
          ...RUNWAY_PACE,
          unit: "pro_units",
          runwayStatus: "lapses",
          headroomPercent: 100,
          headroomCredits: 5,
          burnRateRecentCreditsPerHour: 0.05,
          depletionEtaHours: null,
          nextReliefInHours: null,
          nextReliefCredits: 0,
          resetEvents: [],
          lapsingCredits: 4.25,
          lapseInHours: 15,
          useUpRateCreditsPerHour: 0.33,
          subscriptionEnds: [{ at: new Date(Date.now() + 15 * 3_600_000).toISOString(), weeklyCredits: 5 }],
        }}
      />,
    );

    expect(screen.getByTestId("weekly-runway-verdict")).toHaveTextContent("Unused at end");
    expect(screen.getByTestId("weekly-lapse")).toHaveTextContent(/unused when it ends in ~15h/);
    expect(screen.getByText(/to spend it before the end/)).toBeInTheDocument();
    expect(screen.queryByText(/runs out in/)).not.toBeInTheDocument();
    expect(screen.queryByTestId("runway-eta-marker")).not.toBeInTheDocument();
  });

  it("stretches the timeline horizon so reset events past 48h are not dropped", () => {
    render(
      <WeeklyCreditsPaceCard
        subtitle="Codex · credits"
        pace={{
          ...RUNWAY_PACE,
          depletionEtaHours: 8,
          nextReliefInHours: 12,
          resetEvents: [
            { at: new Date(Date.now() + 12 * 3_600_000).toISOString(), creditsReturned: 100_800 },
            { at: new Date(Date.now() + 72 * 3_600_000).toISOString(), creditsReturned: 50_400 },
          ],
        }}
      />,
    );

    expect(screen.getAllByTestId("runway-reset-tick")).toHaveLength(2);
    expect(screen.getByText("3d")).toBeInTheDocument();
  });

  it("does not crash on an ETA beyond the representable Date range", () => {
    render(<WeeklyCreditsPaceCard subtitle="Codex · credits" pace={{ ...RUNWAY_PACE, depletionEtaHours: 3e9 }} />);

    expect(screen.getByTestId("runway-timeline")).toBeInTheDocument();
    expect(screen.getByTestId("runway-eta-marker")).not.toHaveAttribute("title");
    expect(screen.getByText(/runs out in/)).toBeInTheDocument();
  });

  it("shows steady-state copy instead of an ETA when a measured burn is zero", () => {
    render(
      <WeeklyCreditsPaceCard
        subtitle="Codex · credits"
        pace={{
          ...RUNWAY_PACE,
          burnRateRecentCreditsPerHour: 0,
          depletionEtaHours: null,
        }}
      />,
    );

    expect(screen.getByText("no recent burn — holding steady")).toBeInTheDocument();
    expect(screen.queryByText("not enough recent samples to measure burn")).not.toBeInTheDocument();
    expect(screen.queryByText(/runs out in/)).not.toBeInTheDocument();
    expect(screen.queryByTestId("runway-eta-marker")).not.toBeInTheDocument();
  });

  it("explains an unmeasured burn instead of claiming the pool is holding steady", () => {
    render(
      <WeeklyCreditsPaceCard
        subtitle="Codex · credits"
        pace={{
          ...RUNWAY_PACE,
          burnRateRecentCreditsPerHour: null,
          depletionEtaHours: null,
        }}
      />,
    );

    expect(screen.getByText("not enough recent samples to measure burn")).toBeInTheDocument();
    expect(screen.queryByText("no recent burn — holding steady")).not.toBeInTheDocument();
    expect(screen.queryByText(/runs out in/)).not.toBeInTheDocument();
  });

  it("falls back to the legacy layout when a headroom companion is missing", () => {
    const { unmount } = render(
      <WeeklyCreditsPaceCard subtitle="Codex · credits" pace={{ ...RUNWAY_PACE, headroomPercent: undefined }} />,
    );

    expect(screen.queryByTestId("weekly-runway-verdict")).not.toBeInTheDocument();
    expect(screen.queryByTestId("runway-timeline")).not.toBeInTheDocument();
    expect(screen.getByText("Used now")).toBeInTheDocument();
    unmount();

    render(<WeeklyCreditsPaceCard subtitle="Codex · credits" pace={{ ...RUNWAY_PACE, headroomCredits: undefined }} />);

    expect(screen.queryByTestId("weekly-runway-verdict")).not.toBeInTheDocument();
    expect(screen.queryByTestId("runway-timeline")).not.toBeInTheDocument();
    expect(screen.getByText("Used now")).toBeInTheDocument();
  });

  it("labels demand figures as floors when every account is saturated", () => {
    render(
      <WeeklyCreditsPaceCard
        subtitle="Codex · credits"
        pace={{ ...RUNWAY_PACE, accountCount: 2, saturatedAccountCount: 2 }}
      />,
    );

    expect(screen.getByText("All accounts saturated — demand figures are at-least floors")).toBeInTheDocument();
    expect(screen.getByText(/at ≥6K\/h/)).toBeInTheDocument();
  });

  it("does not label floors while unsaturated accounts remain", () => {
    render(
      <WeeklyCreditsPaceCard
        subtitle="Codex · credits"
        pace={{ ...RUNWAY_PACE, accountCount: 2, saturatedAccountCount: 1 }}
      />,
    );

    expect(
      screen.queryByText("All accounts saturated — demand figures are at-least floors"),
    ).not.toBeInTheDocument();
    expect(screen.getByText(/at ~6K\/h/)).toBeInTheDocument();
  });
});
