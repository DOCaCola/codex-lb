import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AccountUsagePanel } from "@/features/accounts/components/account-usage-panel";
import { useDateDisplayFormatStore } from "@/hooks/use-date-format";
import { createAccountSummary, createAccountTrends } from "@/test/mocks/factories";
import { formatDateTimeInline } from "@/utils/formatters";

describe("AccountUsagePanel", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-01-01T00:00:00.000Z"));
    useDateDisplayFormatStore.setState({ dateDisplayFormat: "iso8601" });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("shows '--' for missing quota percent instead of 0%", () => {
    const account = createAccountSummary({
      usage: {
        primaryRemainingPercent: null,
        secondaryRemainingPercent: 67,
      },
      windowMinutesPrimary: 300,
      windowMinutesSecondary: 10_080,
    });

    render(<AccountUsagePanel account={account} trends={null} />);

    expect(screen.getByText("5h remaining")).toBeInTheDocument();
    expect(screen.getByText("--")).toBeInTheDocument();
  });

  it("hides 5h row for weekly-only accounts", () => {
    const account = createAccountSummary({
      planType: "free",
      usage: {
        primaryRemainingPercent: null,
        secondaryRemainingPercent: 76,
      },
      windowMinutesPrimary: null,
      windowMinutesSecondary: 10_080,
    });

    render(<AccountUsagePanel account={account} trends={null} />);

    expect(screen.queryByText("5h remaining")).not.toBeInTheDocument();
    expect(screen.getByText("Weekly remaining")).toBeInTheDocument();
  });

  it("shows only Monthly for monthly-only free accounts", () => {
    const account = createAccountSummary({
      planType: "free",
      usage: {
        primaryRemainingPercent: null,
        secondaryRemainingPercent: null,
        monthlyRemainingPercent: 95,
      },
      windowMinutesPrimary: null,
      windowMinutesSecondary: null,
      windowMinutesMonthly: 43_200,
      resetAtPrimary: null,
      resetAtSecondary: null,
      resetAtMonthly: "2026-01-31T00:00:00.000Z",
    });

    render(<AccountUsagePanel account={account} trends={null} />);

    expect(screen.getByText("Monthly remaining")).toBeInTheDocument();
    expect(screen.queryByText("5h remaining")).not.toBeInTheDocument();
    expect(screen.queryByText("Weekly remaining")).not.toBeInTheDocument();
  });

  it("renders mapped label for the known gated additional quota limit", () => {
    const account = createAccountSummary({
      additionalQuotas: [
        {
          limitName: "codex_spark",
          meteredFeature: "codex_bengalfox",
          routingPolicy: "inherit",
          primaryWindow: {
            usedPercent: 35,
            resetAt: Math.floor(new Date("2026-01-07T13:00:00.000Z").getTime() / 1000),
            windowMinutes: 300,
          },
          secondaryWindow: null,
        },
      ],
    });

    render(<AccountUsagePanel account={account} trends={null} />);

    expect(screen.getByText("Additional Quotas")).toBeInTheDocument();
    expect(screen.getByText("GPT-5.3-Codex-Spark")).toBeInTheDocument();
    expect(screen.getByText(/35% used/)).toBeInTheDocument();
    expect(screen.getByText("Resets in 6d 13h")).toBeInTheDocument();
  });

  it("renders Reserve in the same additional-quota layout without a routing badge", () => {
    const account = createAccountSummary({ additionalQuotas: [{
      limitName: "gpt-reserve", meteredFeature: "base_model_inference",
      displayLabel: "Luna Reserve", routingPolicy: null, availability: "available",
      primaryWindow: { usedPercent: 25, windowMinutes: 300, resetAt: 1767229200 },
      secondaryWindow: { usedPercent: 60, windowMinutes: 10080, resetAt: null },
    }] });
    render(<AccountUsagePanel account={account} />);
    expect(screen.getByText("Luna Reserve")).toBeInTheDocument();
    expect(screen.getByText("25% used")).toBeInTheDocument();
    expect(screen.getByText("60% used")).toBeInTheDocument();
    expect(screen.getByText("Weekly", { exact: true })).toBeInTheDocument();
    expect(screen.getByTestId("additional-quota-windows")).toHaveClass("sm:grid-cols-2");
    expect(screen.getByText("Resets in 1h 0m")).toBeInTheDocument();
    expect(screen.queryByText("Burn first")).not.toBeInTheDocument();
  });

  it.each(["unavailable", "unknown"] as const)("shows %s Reserve without fabricated usage", (availability) => {
    const account = createAccountSummary({ additionalQuotas: [{
      limitName: "gpt-reserve", meteredFeature: "base_model_inference",
      displayLabel: "Luna Reserve", routingPolicy: null, availability,
      primaryWindow: null, secondaryWindow: null,
    }] });
    render(<AccountUsagePanel account={account} />);
    expect(screen.getByText("Usage unknown")).toBeInTheDocument();
    expect(screen.getByText(availability === "unavailable" ? "Unavailable" : "Availability unknown")).toBeInTheDocument();
    expect(screen.queryByText("0% used")).not.toBeInTheDocument();
    expect(screen.queryByText("100% used")).not.toBeInTheDocument();
  });

  it("keeps a percentage-less window unknown and retains its reset countdown", () => {
    const account = createAccountSummary({ additionalQuotas: [{
      limitName: "gpt-reserve", meteredFeature: "base_model_inference",
      displayLabel: "Luna Reserve", routingPolicy: null, availability: "available",
      primaryWindow: { usedPercent: null, windowMinutes: 300, resetAt: 1767229200 },
      secondaryWindow: null,
    }] });
    render(<AccountUsagePanel account={account} />);
    expect(screen.getByText("Usage unknown")).toBeInTheDocument();
    expect(screen.getByText("Resets in 1h 0m")).toBeInTheDocument();
    expect(screen.queryByText("0% used")).not.toBeInTheDocument();
  });

  it("renders request log usage summary when available", () => {
    const account = createAccountSummary({
      requestUsage: {
        requestCount: 7,
        totalTokens: 51_480,
        cachedInputTokens: 41_470,
        totalCostUsd: 0.13,
        pricedRequests: 7,
        unpricedRequests: 0,
        unmeteredRequests: 0,
        coverageUnknown: false,
      },
    });

    render(<AccountUsagePanel account={account} trends={null} />);

    expect(screen.getByText("Request logs total")).toBeInTheDocument();
    expect(screen.getByText(/\$0\.13/)).toBeInTheDocument();
    expect(screen.getByText(/51\.48K tok/)).toBeInTheDocument();
  });

  it("renders usage reset credit availability when provided", () => {
    const account = createAccountSummary();

    render(
      <AccountUsagePanel
        account={account}
        trends={null}
        resetCredits={{ availableCount: 3 }}
      />,
    );

    expect(screen.getByText("Usage resets")).toBeInTheDocument();
    expect(screen.getByText("3 available")).toBeInTheDocument();
  });

  it("shows the nearest reset-credit expiry when provided", () => {
    const expiresAt = "2026-01-01T02:34:56.000Z";
    const isoExpiry = formatDateTimeInline(expiresAt, "iso8601");
    const account = createAccountSummary({
      resetCreditNearestExpiresAt: expiresAt,
    });

    render(
      <AccountUsagePanel
        account={account}
        trends={null}
        resetCredits={{ availableCount: 3 }}
      />,
    );

    expect(
      screen.getByText((_, element) => {
        const text = element?.textContent ?? "";
        return text.startsWith("Expires ") && text.includes("(2h 34m)") && !text.includes("available");
      }),
    ).toBeInTheDocument();
    const row = screen.getByText("Usage resets").closest("div");
    const rowText = row?.textContent ?? "";
    expect(rowText.indexOf("Expires ")).toBeGreaterThan(-1);
    expect(rowText.indexOf("Expires ")).toBeLessThan(rowText.indexOf("3 available"));
    expect(rowText).toContain(isoExpiry);

    act(() => {
      useDateDisplayFormatStore.setState({ dateDisplayFormat: "default" });
    });

    expect(row?.textContent).toContain(formatDateTimeInline(expiresAt, "default"));
    expect(row?.textContent).not.toContain(isoExpiry);
  });

  it("renders a usage reset action when provided", () => {
    const account = createAccountSummary({ accountId: "acc_reset" });
    const onReset = vi.fn();

    render(
      <AccountUsagePanel
        account={account}
        trends={null}
        resetCredits={{ availableCount: 1 }}
        onReset={onReset}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Reset usage" }));

    expect(onReset).toHaveBeenCalledWith("acc_reset");
    expect(onReset).toHaveBeenCalledTimes(1);
  });

  it("shows the weekly plan legend when scheduled trend data exists", () => {
    const account = createAccountSummary();
    const trends = createAccountTrends(account.accountId, {
      secondaryScheduled: [
        { t: "2026-01-01T00:00:00.000Z", v: 100 },
        { t: "2026-01-01T01:00:00.000Z", v: 99.4 },
      ],
    });

    render(<AccountUsagePanel account={account} trends={trends} />);

    expect(screen.getByText("Weekly plan")).toBeInTheDocument();
  });

  it("shows trends when only secondary scheduled trend points are present", () => {
    const account = createAccountSummary();
    const trends = createAccountTrends(account.accountId, {
      primary: [],
      secondary: [],
      secondaryScheduled: [
        { t: "2026-01-01T00:00:00.000Z", v: 100 },
        { t: "2026-01-01T06:00:00.000Z", v: 92 },
      ],
    });

    render(<AccountUsagePanel account={account} trends={trends} />);

    expect(screen.getByText("7-day trend")).toBeInTheDocument();
    expect(screen.getByText("Weekly plan")).toBeInTheDocument();
    expect(screen.queryByText("Announced reset")).not.toBeInTheDocument();
  });

  it("marks an announced reset observed within the trend's range", () => {
    const account = createAccountSummary();
    const trends = createAccountTrends(account.accountId, {
      secondary: [
        { t: "2026-01-01T00:00:00.000Z", v: 20 },
        { t: "2026-01-03T00:00:00.000Z", v: 100 },
      ],
      primary: [],
    });
    const announcement = {
      id: "inside",
      resetsAt: "2026-01-02T18:00:00Z",
      comment: "Limits reset for everyone",
      url: "https://example.com/status/1",
      state: "closed" as const,
      accountsTotal: 1,
      accountsReset: 1,
      observations: [],
    };

    render(
      <AccountUsagePanel
        account={account}
        trends={trends}
        announcedResets={[
          { announcement, observedAt: "2026-01-02T18:20:00Z" },
          { announcement: { ...announcement, id: "before", comment: "Older reset" }, observedAt: "2025-12-20T18:20:00Z" },
        ]}
      />,
    );

    expect(screen.getByText("Announced reset")).toBeInTheDocument();
    const marker = screen.getByTestId("announced-reset-marker");
    expect(marker).toHaveTextContent(/^Announced reset observed .+ · Limits reset for everyone · example\.com$/);
    expect(screen.queryByText("Older reset")).not.toBeInTheDocument();
  });
  it("omits the 5h legend for a monthly-only trend", () => {
    const account = createAccountSummary({
      windowMinutesPrimary: null, windowMinutesSecondary: null, windowMinutesMonthly: 43200,
      usage: { primaryRemainingPercent: null, secondaryRemainingPercent: null, monthlyRemainingPercent: 85 },
    });
    render(<AccountUsagePanel account={account} trends={createAccountTrends(account.accountId, {
      primary: [], secondary: [{ t: "2026-01-01T00:00:00Z", v: 85 }], secondaryScheduled: [],
    })} />);
    expect(screen.queryByText("5h")).not.toBeInTheDocument();
    expect(screen.getByText("Monthly")).toBeInTheDocument();
  });

  it("resets smoothed quota values when switching from dual-window to monthly-only accounts", () => {
    const { rerender } = render(<AccountUsagePanel account={createAccountSummary()} />);
    expect(screen.getByText("5h remaining")).toBeInTheDocument();
    rerender(<AccountUsagePanel account={createAccountSummary({
      accountId: "monthly-account", windowMinutesPrimary: null, windowMinutesSecondary: null,
      windowMinutesMonthly: 43200,
      usage: { primaryRemainingPercent: null, secondaryRemainingPercent: null, monthlyRemainingPercent: 85 },
    })} />);
    expect(screen.queryByText("5h remaining")).not.toBeInTheDocument();
    expect(screen.queryByText("Weekly remaining")).not.toBeInTheDocument();
    expect(screen.getByText("Monthly remaining")).toBeInTheDocument();
    expect(screen.getByText("85%")).toBeInTheDocument();
  });

});
