import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { QuotaResetAnnouncement } from "@/features/accounts/quota-reset-announcements";
import { renderDashboardAccounts } from "@/features/dashboard/test-utils";
import { createAccountSummary, createQuotaResetAnnouncement } from "@/test/mocks/factories";

const inMinutes = (minutes: number) => new Date(Date.now() + minutes * 60_000).toISOString();

function renderCard(announcement: Partial<QuotaResetAnnouncement>) {
  renderDashboardAccounts(
    {
      accounts: [
        createAccountSummary({
          usage: { primaryRemainingPercent: 60, secondaryRemainingPercent: 40, monthlyRemainingPercent: null },
          resetAtPrimary: inMinutes(90.5),
          resetAtSecondary: inMinutes(3 * 1440 + 0.5),
        }),
      ],
    },
    { context: { announcement: createQuotaResetAnnouncement(announcement) } },
  );
  const card = screen.getByTestId("dashboard-account-card");
  const marked = (state: string) => card.querySelectorAll(`[data-announced="${state}"]`);
  return { ahead: marked("ahead"), passed: marked("passed"), marked, card };
}

describe("dashboard account card with an announced reset", () => {
  it("counts the weekly limit down to the announced time, as an estimate", () => {
    const { ahead, passed, card } = renderCard({ resetsAt: inMinutes(30 * 60 + 0.5) });

    expect(passed).toHaveLength(0);
    expect(ahead).toHaveLength(1);
    expect(ahead[0]).toHaveTextContent(/^~1d 6h$/);
    expect(ahead[0]).toHaveAttribute("title", "Announced reset, own reset in 3d 0h");
    // The 5h limit resets on its own first and keeps its countdown.
    expect(within(card).getByText("1h 30m")).not.toHaveAttribute("data-announced");
  });

  it("shows the account's own countdown again once the announced time has passed", () => {
    const { ahead, passed } = renderCard({ resetsAt: inMinutes(-70) });

    expect(ahead).toHaveLength(0);
    expect(passed).toHaveLength(1);
    expect(passed[0]).toHaveTextContent(/^3d 0h$/);
    expect(passed[0].getAttribute("title")).toMatch(/^Announced reset expected at .+, not observed yet$/);
  });

  it("keeps the account's own countdown while the announcement names no time", () => {
    const { marked } = renderCard({ resetsAt: null });

    expect(marked("open")).toHaveLength(1);
    expect(marked("open")[0]).toHaveTextContent(/^3d 0h$/);
    expect(marked("open")[0]).toHaveAttribute("title", "Reset announced, time open. Own reset in 3d 0h");
  });

  it("expects the reset at any moment once the provider confirmed it", () => {
    const { marked } = renderCard({ resetsAt: null, confirmedAt: inMinutes(-20) });

    expect(marked("confirmed")).toHaveLength(1);
    expect(marked("confirmed")[0]).toHaveTextContent(/^any moment$/);
    expect(marked("confirmed")[0].getAttribute("title")).toMatch(/^Announced reset confirmed at .+, not received yet$/);
  });
});
