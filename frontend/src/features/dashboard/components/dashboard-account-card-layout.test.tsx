import { fireEvent, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { renderDashboardAccounts } from "@/features/dashboard/test-utils";
import { noticeHeadline, type ProviderNotice } from "@/features/accounts/provider-summary";
import { createClaudeAccount } from "@/features/claude/test-fixtures";
import { createOpenRouterAccount } from "@/features/openrouter/test-fixtures";
import { money } from "@/features/openrouter/display-values";
import { createAccountSummary } from "@/test/mocks/factories";

describe("dashboard account card layout", () => {
  it("marks Codex accounts in turbo mode and cancels turbo from the badge", async () => {
    const onCancelTurbo = vi.fn();
    renderDashboardAccounts(
      {
        accounts: [
          createAccountSummary({
            accountId: "acc_turbo",
            turboEnabledAt: "2026-12-01T08:00:00Z",
            turboModels: [{ model: "gpt-6.2-sol", fast: true, ultrafast: true }],
          }),
          createAccountSummary({ accountId: "acc_plain" }),
        ],
      },
      { actions: { onCancelTurbo } },
    );
    const [turbo, plain] = screen.getAllByTestId("dashboard-account-card");
    expect(within(plain).queryByTestId("turbo-badge")).not.toBeInTheDocument();

    fireEvent.click(within(turbo).getByTestId("turbo-badge"));
    expect(await screen.findByText("Turbo mode is on")).toBeInTheDocument();
    expect(screen.getByText("Ultrafast on every model")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Cancel turbo" }));
    expect(onCancelTurbo).toHaveBeenCalledWith(expect.objectContaining({ accountId: "acc_turbo" }));
  });

  it("gives Codex cards with and without a notice the same bottom slots", () => {
    renderDashboardAccounts({
      accounts: [
        createAccountSummary({ accountId: "acc_ok" }),
        createAccountSummary({ accountId: "acc_paused", status: "paused" }),
        createAccountSummary({ accountId: "acc_empty", creditsBalance: 0, remainingCreditsPrimary: null, remainingCreditsSecondary: null }),
      ],
    });
    for (const card of screen.getAllByTestId("dashboard-account-card")) {
      const bottom = within(card).getByTestId("account-card-bottom");
      expect(card.lastElementChild).toBe(bottom);
      expect([...bottom.children].map((child) => child.getAttribute("data-testid"))).toEqual([
        "account-card-footer",
        "account-card-strip-slot",
      ]);
    }
    const [ok, paused, empty] = screen.getAllByTestId("dashboard-account-card");
    expect(within(ok).queryByTestId("account-card-strip")).not.toBeInTheDocument();
    expect(within(paused).getByTestId("account-card-strip")).toBeInTheDocument();
    expect(within(empty).getByTestId("account-card-footer")).toHaveTextContent("≈0 + 0 credits");
  });

  it("adds the purchased credits spent today only when there are any", () => {
    const drained = { creditsBalance: 53_041.09, remainingCreditsPrimary: null, remainingCreditsSecondary: 0 };
    renderDashboardAccounts({
      accounts: [
        createAccountSummary({ ...drained, accountId: "acc_spending", creditsSpentToday: 3_569.85 }),
        createAccountSummary({ ...drained, accountId: "acc_idle", creditsSpentToday: 0 }),
      ],
    });
    const [spending, idle] = screen.getAllByTestId("dashboard-account-card");
    expect(within(spending).getByTestId("account-card-footer")).toHaveTextContent("≈0 + 53,041 credits · 3,570 today");
    expect(within(idle).getByTestId("account-card-footer")).toHaveTextContent("≈0 + 53,041 credits");
    expect(within(idle).getByTestId("account-card-footer")).not.toHaveTextContent("· 0 today");
  });

  it("hatches the share a usage limit keeps back on the bar it applies to", () => {
    renderDashboardAccounts({
      accounts: [
        createAccountSummary({
          accountId: "acc_reserve",
          effectiveLimitSecondary: 80,
          usage: { primaryRemainingPercent: 82, secondaryRemainingPercent: 46, monthlyRemainingPercent: null },
        }),
        createAccountSummary({ accountId: "acc_plain" }),
      ],
    });
    const [reserved, plain] = screen.getAllByTestId("dashboard-account-card");
    expect(within(reserved).getByTestId("limit-reserved")).toHaveStyle({ width: "20%" });
    expect(within(reserved).getByText("20% reserved for you")).toBeInTheDocument();
    expect(within(plain).queryByTestId("limit-reserved")).not.toBeInTheDocument();
  });

  it("reserves the status-strip slot on cards of every provider", () => {
    renderDashboardAccounts({ openRouterAccounts: [createOpenRouterAccount()] });
    const card = screen.getByTestId("dashboard-account-card");
    expect(within(card).getByTestId("account-card-strip-slot")).toBeEmptyDOMElement();
    expect(within(card).queryByTestId("account-card-footer")).not.toBeInTheDocument();
  });

  it("offers banked Claude reset grants in the footer corner, outside the status strip", () => {
    const onClaudeResetGrants = vi.fn();
    renderDashboardAccounts(
      {
        claudeAccounts: [
          createClaudeAccount({ id: "claude_banked", availableResetGrants: 2, resetGrantNearestExpiresAt: null }),
          createClaudeAccount({ id: "claude_none", availableResetGrants: 0, resetGrantNearestExpiresAt: null }),
        ],
      },
      { actions: { onClaudeResetGrants } },
    );
    const [banked, none] = screen.getAllByTestId("dashboard-account-card");
    expect(within(banked).getByTestId("account-card-strip-slot")).toBeEmptyDOMElement();
    fireEvent.click(within(within(banked).getByTestId("account-card-footer")).getByRole("button"));
    expect(onClaudeResetGrants).toHaveBeenCalledWith("claude_banked");
    expect(within(none).queryByTestId("account-card-footer")).not.toBeInTheDocument();
  });

  it("shows the time left until a notice ends", () => {
    const now = Date.parse("2026-11-01T10:00:00Z");
    const limit: ProviderNotice = {
      tone: "bad",
      text: "",
      label: "Weekly limit · back",
      until: { at: "2026-11-07T09:00:00Z", kind: "cooldown" },
    };
    const subscription: ProviderNotice = {
      tone: "warn",
      text: "",
      label: "Subscription ends",
      until: { at: "2026-11-01T17:00:00Z", kind: "expiry" },
    };
    expect(noticeHeadline(limit, now)).toBe("Weekly limit · back in 5d 23h");
    expect(noticeHeadline(subscription, now)).toBe("Subscription ends in 7h 0m");
    expect(noticeHeadline({ ...subscription, until: { at: "2026-11-08T13:00:00Z", kind: "expiry" } }, now)).toBe(
      "Subscription ends in 7d",
    );
    expect(noticeHeadline({ ...limit, label: "Paused", until: null }, now)).toBe("Paused");
  });

  it("keeps the reset-credit button on the credits line when the account is limited", () => {
    const limited = createAccountSummary({
      status: "quota_exceeded",
      availableResetCredits: 2,
      usage: { primaryRemainingPercent: 50, secondaryRemainingPercent: 0, monthlyRemainingPercent: null },
    });
    const cards = renderDashboardAccounts({ accounts: [limited] });
    const card = screen.getByTestId("dashboard-account-card");
    expect(within(within(card).getByTestId("account-card-footer")).getByRole("button", { name: /2 resets/ })).toBeInTheDocument();
    expect(within(within(card).getByTestId("account-card-strip")).queryByRole("button")).not.toBeInTheDocument();
    cards.unmount();

    renderDashboardAccounts({ accounts: [limited] }, { view: "list" });
    expect(within(screen.getByTestId("dashboard-account-row")).getByRole("button", { name: /2 resets/ })).toBeInTheDocument();
  });

  it("offers reset credits on every list row that has them, whatever the account's state", () => {
    const available = createAccountSummary({ availableResetCredits: 1 });
    const paused = createAccountSummary({
      accountId: "acc_paused",
      email: "paused@example.com",
      displayName: "paused@example.com",
      status: "paused",
      availableResetCredits: 3,
    });
    const without = createAccountSummary({
      accountId: "acc_none",
      email: "none@example.com",
      displayName: "none@example.com",
      availableResetCredits: 0,
    });
    renderDashboardAccounts({ accounts: [available, paused, without] }, { view: "list" });
    const rows = screen.getAllByTestId("dashboard-account-row");
    const row = (email: string) => rows.find((candidate) => within(candidate).queryByText(email))!;
    expect(within(row("primary@example.com")).getByRole("button", { name: /1 reset/ })).toBeEnabled();
    expect(within(row("paused@example.com")).getByRole("button", { name: /Resume/ })).toBeInTheDocument();
    expect(within(row("paused@example.com")).getByRole("button", { name: /3 resets/ })).toBeDisabled();
    expect(within(row("none@example.com")).queryByRole("button", { name: /reset/ })).not.toBeInTheDocument();
  });

  it("gives grid rows the height of the tallest card from two columns on", () => {
    renderDashboardAccounts({ accounts: [createAccountSummary()] });
    const grid = screen.getByTestId("dashboard-account-cards");
    expect(grid).toHaveClass("@min-[38.25rem]/cards:auto-rows-fr");
    expect(grid).not.toHaveClass("auto-rows-fr");
    expect(grid.parentElement).toHaveClass("@container/cards");
  });

  it("formats OpenRouter amounts like every other dashboard amount", () => {
    renderDashboardAccounts({ openRouterAccounts: [createOpenRouterAccount()] });
    expect(within(screen.getByTestId("dashboard-account-card")).getByText("$1.25")).toBeInTheDocument();
    expect(money(5.7394)).toBe("$5.7394");
    expect(money(0)).toBe("$0.00");
  });
});
