import { beforeEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";

import { summarizeEntry, type ProviderSummary } from "@/features/accounts/provider-summary";
import type { QuotaResetAnnouncement } from "@/features/accounts/quota-reset-announcements";
import { summaryContext } from "@/features/accounts/test-utils";
import { useAuthStore } from "@/features/auth/hooks/use-auth";
import { useDashboardPreferencesStore } from "@/hooks/use-dashboard-preferences";
import { usePrivacyStore } from "@/hooks/use-privacy";
import { createAccountSummary, createQuotaResetAnnouncement } from "@/test/mocks/factories";
import { server } from "@/test/mocks/server";
import { renderWithProviders } from "@/test/utils";

import { UpcomingEventsSection } from "./upcoming-events";

const inHours = (hours: number) => new Date(Date.now() + hours * 3_600_000).toISOString();

/** A rate-limited Codex account whose 5h window resets after the given hours. */
function limited(id: string, hours: number): ProviderSummary {
  return summarizeEntry(
    {
      kind: "codex",
      account: createAccountSummary({
        accountId: id,
        email: `${id}@example.com`,
        displayName: `${id}@example.com`,
        status: "rate_limited",
        usage: { primaryRemainingPercent: 0, secondaryRemainingPercent: 50, monthlyRemainingPercent: null },
        resetAtPrimary: inHours(hours),
        resetAtSecondary: inHours(150),
      }),
    },
    summaryContext(),
  );
}

function renderSection(summaries: ProviderSummary[], announcement: QuotaResetAnnouncement | null = null) {
  return renderWithProviders(
    <UpcomingEventsSection summaries={summaries} subscriptionEnds={[]} announcement={announcement} pools={[]} />,
  );
}

function announced(overrides: Partial<QuotaResetAnnouncement> = {}): QuotaResetAnnouncement {
  return createQuotaResetAnnouncement({
    resetsAt: inHours(6),
    comment: "Limits reset for everyone",
    url: "https://example.com/status/1",
    ...overrides,
  });
}

function source(
  provider: QuotaResetAnnouncement["sources"][number]["provider"],
  role: QuotaResetAnnouncement["sources"][number]["role"],
): QuotaResetAnnouncement["sources"][number] {
  return {
    provider,
    role,
    postId: "2134162240869916889",
    postUrl: "https://x.com/thsottiaux/status/2134162240869916889",
    postedAt: inHours(-0.5),
    firstSeenAt: inHours(-0.4),
    expectedAt: null,
    expired: false,
  };
}

describe("UpcomingEventsSection", () => {
  beforeEach(() => {
    useDashboardPreferencesStore.setState({ upcomingHorizon: "24h" });
    usePrivacyStore.setState({ blurred: false });
    useAuthStore.setState({ permissions: [] });
  });

  it("says when nothing is scheduled", () => {
    renderSection([]);

    expect(screen.getByText("Nothing scheduled in the next 24 hours.")).toBeInTheDocument();
  });

  it("links the account coming back and blurs its name in privacy mode", () => {
    usePrivacyStore.setState({ blurred: true });
    renderSection([limited("plus-2", 2)]);

    const row = screen.getByTestId("upcoming-event");
    expect(row).toHaveTextContent("back · 5h resets");
    const link = within(row).getByRole("link", { name: "plus-2@example.com" });
    expect(link).toHaveAttribute("href", "/providers/plus-2");
    expect(link).toHaveClass("privacy-blur");
  });

  it("looks a week ahead under day headings and remembers the choice", async () => {
    const user = userEvent.setup();
    renderSection([limited("soon", 2), limited("later", 72)]);

    expect(screen.getAllByTestId("upcoming-event")).toHaveLength(1);
    expect(screen.queryByRole("heading", { level: 3 })).not.toBeInTheDocument();

    await user.click(within(screen.getByRole("group", { name: "Coming up horizon" })).getByRole("button", { name: "7d" }));

    expect(screen.getAllByTestId("upcoming-event")).toHaveLength(2);
    expect(screen.getAllByRole("heading", { level: 3 }).length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("2 in the next 7 days")).toBeInTheDocument();
    expect(window.localStorage.getItem("codex-lb-dashboard-upcoming-horizon")).toBe("7d");
  });

  it("shows eight rows until asked for all", async () => {
    const user = userEvent.setup();
    renderSection(Array.from({ length: 10 }, (_, index) => limited(`acc-${index}`, 1 + index)));

    expect(screen.getAllByTestId("upcoming-event")).toHaveLength(8);
    await user.click(screen.getByRole("button", { name: "Show all (10)" }));

    expect(screen.getAllByTestId("upcoming-event")).toHaveLength(10);
  });

  describe("announced reset", () => {
    it("shows the announcement with its comment and link, as an estimate", () => {
      renderSection([], announced());

      const row = screen.getByTestId("upcoming-event");
      expect(row).toHaveAttribute("data-announced", "upcoming");
      expect(row).toHaveTextContent("Announced");
      expect(row).toHaveTextContent("All Codex accounts announced reset of weekly and 5h limits");
      expect(within(row).getByTitle("Announced time, an estimate")).toHaveTextContent("~");
      expect(within(row).getByTestId("announced-reset-note")).toHaveTextContent("Limits reset for everyone · example.com");
      expect(within(row).getByRole("link", { name: "example.com" })).toHaveAttribute("href", "https://example.com/status/1");
    });

    it("says how far the rollout is once accounts have reset", () => {
      renderSection(
        [],
        announced({
          resetsAt: inHours(-1),
          state: "rolling",
          accountsReset: 1,
          observations: [{ accountId: "a", window: "secondary", windowMinutes: 10_080, observedAt: inHours(-0.5) }],
        }),
      );

      const row = screen.getByTestId("upcoming-event");
      expect(row).toHaveAttribute("data-announced", "rolling");
      expect(row).toHaveTextContent("rolling out");
      expect(row).toHaveTextContent(/announced reset · 1 of 3 accounts reset, first at /);
    });

    it("flags an announcement whose time passed without a reset", () => {
      renderSection([], announced({ resetsAt: inHours(-1.2), state: "overdue" }));

      const row = screen.getByTestId("upcoming-event");
      expect(row).toHaveAttribute("data-announced", "overdue");
      expect(row).toHaveTextContent("1h 12m ago");
      expect(row).toHaveTextContent("announced reset not observed yet");
      expect(row).toHaveTextContent("not confirmed yet");
    });

    it("lists a post that only a tracker has sighted, with the time left open", () => {
      renderSection(
        [],
        announced({ resetsAt: null, announcedAt: inHours(-0.5), comment: null, url: null, sources: [source("tokenusage", "sighting")] }),
      );

      const row = screen.getByTestId("upcoming-event");
      expect(row).toHaveAttribute("data-announced", "open");
      expect(row).toHaveTextContent("post 30m ago");
      expect(row).toHaveTextContent("All Codex accounts reset post detected, details pending");
      expect(within(row).getByTestId("announced-reset-feeds")).toHaveTextContent(/^via TokenUsage$/);
      expect(row).toHaveTextContent("time open");
    });

    it("names the trackers of a reset announced without a time and groups it apart from the days", () => {
      useDashboardPreferencesStore.setState({ upcomingHorizon: "7d" });
      renderSection(
        [limited("acc", 2)],
        announced({ resetsAt: null, sources: [source("nextreset", "announcement"), source("tokenusage", "sighting")] }),
      );

      expect(screen.getByRole("heading", { name: "Announced" })).toBeInTheDocument();
      const row = screen.getAllByTestId("upcoming-event")[0];
      expect(row).toHaveTextContent("announced reset of weekly and 5h limits, time open");
      expect(within(row).getByTestId("announced-reset-feeds")).toHaveTextContent(/^· via TokenUsage, NextReset$/);
    });

    it("shows a confirmed reset at its confirmation, with the time it stays open", () => {
      renderSection(
        [],
        announced({
          resetsAt: null,
          confirmedAt: inHours(-1),
          state: "rolling",
          accountsReset: 2,
          observations: [
            { accountId: "a", window: "secondary", windowMinutes: 10_080, observedAt: inHours(-0.5) },
            { accountId: "b", window: "secondary", windowMinutes: 10_080, observedAt: inHours(-0.4) },
          ],
        }),
      );

      const row = screen.getByTestId("upcoming-event");
      expect(row).toHaveAttribute("data-announced", "confirmed");
      expect(row).toHaveTextContent("Confirmed");
      expect(row).toHaveTextContent("All Codex accounts reset confirmed · 2 of 3 accounts reset");
      expect(row).toHaveTextContent(/open until /);
    });

    it("offers the entry only to users who may change operations", () => {
      renderSection([], announced());

      expect(screen.queryByRole("button", { name: "Edit announced reset" })).not.toBeInTheDocument();
    });

    it("announces a reset from the section header", async () => {
      const user = userEvent.setup();
      useAuthStore.setState({ permissions: ["ops:write:all"] });
      const saved = vi.fn();
      server.use(
        http.put("/api/quota-reset-announcements/current", async ({ request }) => {
          saved(await request.json());
          return HttpResponse.json({ announcements: [] });
        }),
      );
      renderSection([]);

      await user.click(screen.getByRole("button", { name: "Announce reset" }));
      const dialog = screen.getByRole("dialog", { name: "Announced Codex reset" });
      expect(within(dialog).queryByRole("button", { name: "Remove" })).not.toBeInTheDocument();
      await user.type(within(dialog).getByLabelText("Expected reset"), "2099-11-15T18:00");
      await user.type(within(dialog).getByLabelText("Comment"), "Reset after the rollout");
      expect(within(dialog).getByText("23 / 120")).toBeInTheDocument();
      await user.click(within(dialog).getByRole("button", { name: "Save" }));

      await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
      expect(saved).toHaveBeenCalledWith({
        resetsAt: new Date("2099-11-15T18:00").toISOString(),
        comment: "Reset after the rollout",
        url: null,
      });
    });
  });
});
