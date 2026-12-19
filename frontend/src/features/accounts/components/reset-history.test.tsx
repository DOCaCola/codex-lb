import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

import { ResetHistoryCard } from "@/features/accounts/components/reset-history";
import { createQuotaResetAnnouncement, createQuotaResetEvent } from "@/test/mocks/factories";
import { server } from "@/test/mocks/server";
import { renderWithProviders } from "@/test/utils";

const EVENTS = [
  createQuotaResetEvent({ id: "redeemed", kind: "redeemed", usedPercentBefore: 26, observedAt: "2026-12-12T20:38:00Z" }),
  createQuotaResetEvent({ id: "refill", window: "primary", windowMinutes: 300, usedPercentBefore: 4, observedAt: "2026-12-12T18:40:00Z" }),
  createQuotaResetEvent({ id: "weekly", observedAt: "2026-12-11T23:57:00Z" }),
  createQuotaResetEvent({ id: "surprise", kind: "unexpected", usedPercentBefore: 55, observedAt: "2026-12-08T11:00:00Z" }),
  createQuotaResetEvent({
    id: "announced-weekly",
    kind: "announced",
    announcementId: "announcement-1",
    comment: "Tomorrow, we reset again",
    url: "https://x.com/thsottiaux/status/1",
    usedPercentBefore: 68,
    observedAt: "2026-12-03T07:38:00Z",
  }),
  createQuotaResetEvent({
    id: "announced-5h",
    kind: "announced",
    announcementId: "announcement-1",
    comment: "Tomorrow, we reset again",
    url: "https://x.com/thsottiaux/status/1",
    window: "primary",
    windowMinutes: 300,
    usedPercentBefore: 12,
    observedAt: "2026-12-03T07:38:00Z",
  }),
];

function rowTexts() {
  return screen.getAllByTestId("reset-history-row").map((row) => [row.getAttribute("data-kind"), row.textContent]);
}

describe("ResetHistoryCard", () => {
  it("lists the resets by kind and hides regular 5h refills until asked", async () => {
    const user = userEvent.setup();
    renderWithProviders(<ResetHistoryCard events={EVENTS} />);

    expect(rowTexts()).toEqual([
      ["redeemed", expect.stringMatching(/WeeklyRedeemed26% → 0%Reset credit redeemed$/)],
      ["scheduled", expect.stringMatching(/WeeklyScheduled100% → 0%Own weekly reset$/)],
      ["unexpected", expect.stringMatching(/WeeklySurprise55% → 0%No announcement or redemption known$/)],
      ["announced", expect.stringMatching(/Weekly \+ 5hAnnounced68% → 0%Tomorrow, we reset again · x\.com$/)],
    ]);

    await user.click(within(screen.getByRole("group", { name: "Resets shown" })).getByRole("button", { name: "All" }));

    expect(rowTexts()[1]).toEqual(["scheduled", expect.stringMatching(/5hScheduled4% → 0%Regular 5h refill$/)]);
  });

  it("says how an announced reset arrived relative to its announcement", async () => {
    server.use(
      http.get("/api/quota-reset-announcements", () =>
        HttpResponse.json({
          announcements: [
            createQuotaResetAnnouncement({
              state: "closed",
              resetsAt: "2026-12-03T03:00:00Z",
              confirmedAt: "2026-12-03T07:47:00Z",
            }),
          ],
        }),
      ),
    );
    renderWithProviders(<ResetHistoryCard events={EVENTS} />);

    await waitFor(() =>
      expect(screen.getAllByTestId("reset-history-row").at(-1)).toHaveTextContent(/4h 38m after the announced time · confirmed /),
    );
  });
});
