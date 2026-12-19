import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { QuotaResetAnnouncement } from "@/features/accounts/quota-reset-announcements";
import { renderDashboardAccounts } from "@/features/dashboard/test-utils";
import { createAccountSummary } from "@/test/mocks/factories";

const inMinutes = (minutes: number) => new Date(Date.now() + minutes * 60_000).toISOString();

function announcement(resetsAt: string): QuotaResetAnnouncement {
  return {
    id: "announcement-1",
    resetsAt,
    comment: null,
    url: null,
    state: "upcoming",
    accountsTotal: 1,
    accountsReset: 0,
    observations: [],
  };
}

function renderCard(resetsAt: string) {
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
    { context: { announcement: announcement(resetsAt) } },
  );
  const card = screen.getByTestId("dashboard-account-card");
  return { ahead: card.querySelectorAll('[data-announced="ahead"]'), passed: card.querySelectorAll('[data-announced="passed"]'), card };
}

describe("dashboard account card with an announced reset", () => {
  it("counts the weekly limit down to the announced time, as an estimate", () => {
    const { ahead, passed, card } = renderCard(inMinutes(30 * 60 + 0.5));

    expect(passed).toHaveLength(0);
    expect(ahead).toHaveLength(1);
    expect(ahead[0]).toHaveTextContent(/^~1d 6h$/);
    expect(ahead[0]).toHaveAttribute("title", "Announced reset, own reset in 3d 0h");
    // The 5h limit resets on its own first and keeps its countdown.
    expect(within(card).getByText("1h 30m")).not.toHaveAttribute("data-announced");
  });

  it("shows the account's own countdown again once the announced time has passed", () => {
    const { ahead, passed } = renderCard(inMinutes(-70));

    expect(ahead).toHaveLength(0);
    expect(passed).toHaveLength(1);
    expect(passed[0]).toHaveTextContent(/^3d 0h$/);
    expect(passed[0].getAttribute("title")).toMatch(/^Announced reset expected at .+, not observed yet$/);
  });
});
