import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it, vi } from "vitest";

import type { QuotaResetAnnouncement } from "@/features/accounts/quota-reset-announcements";
import { server } from "@/test/mocks/server";
import { createQuotaResetAnnouncement } from "@/test/mocks/factories";
import { renderWithProviders } from "@/test/utils";

import { AnnouncedResetDialog } from "./announced-reset-dialog";

const OPEN: QuotaResetAnnouncement = createQuotaResetAnnouncement({
  // Seconds are not part of the input, so only an unchanged time can keep them.
  resetsAt: "2020-01-02T03:04:30Z",
  comment: "Limits reset for everyone",
  url: "https://example.com/status/1",
  state: "overdue",
});

function savedBodies() {
  const saved = vi.fn();
  server.use(
    http.put("/api/quota-reset-announcements/current", async ({ request }) => {
      saved(await request.json());
      return HttpResponse.json({ announcements: [] });
    }),
  );
  return saved;
}

describe("AnnouncedResetDialog", () => {
  it("keeps the saved time of a passed announcement when only its comment changes", async () => {
    const user = userEvent.setup();
    const saved = savedBodies();
    const onClose = vi.fn();
    renderWithProviders(<AnnouncedResetDialog announcement={OPEN} onClose={onClose} />);

    const comment = screen.getByLabelText("Comment");
    await user.clear(comment);
    await user.type(comment, "Delayed");
    await user.clear(screen.getByLabelText("Link"));
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(saved).toHaveBeenCalledWith({ resetsAt: OPEN.resetsAt, comment: "Delayed", url: null });
  });

  it("announces a reset without a time", async () => {
    const user = userEvent.setup();
    const saved = savedBodies();
    const onClose = vi.fn();
    renderWithProviders(<AnnouncedResetDialog announcement={null} onClose={onClose} />);

    await user.click(screen.getByLabelText("Time not known yet"));
    expect(screen.getByLabelText("Expected reset")).toBeDisabled();
    await user.type(screen.getByLabelText("Comment"), "By end of day");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(saved).toHaveBeenCalledWith({ resetsAt: null, comment: "By end of day", url: null });
    expect(screen.queryByTestId("announced-reset-sources")).not.toBeInTheDocument();
  });

  it("lists what each tracker last reported and gives an open entry a time", async () => {
    const user = userEvent.setup();
    const saved = savedBodies();
    const post = {
      postId: "1",
      postUrl: "https://x.com/thsottiaux/status/1",
      postedAt: "2026-12-19T05:41:00Z",
      expired: false,
    };
    renderWithProviders(
      <AnnouncedResetDialog
        announcement={createQuotaResetAnnouncement({
          resetsAt: null,
          sources: [
            { ...post, provider: "tokenusage", role: "sighting", firstSeenAt: "2026-12-19T05:42:08Z", expectedAt: null },
            { ...post, provider: "nextreset", role: "announcement", firstSeenAt: "2026-12-19T05:50:00Z", expectedAt: null },
            { ...post, provider: "nextreset", role: "confirmation", firstSeenAt: "2026-12-19T09:00:00Z", expectedAt: null },
          ],
        })}
        onClose={vi.fn()}
      />,
    );

    const rows = within(screen.getByTestId("announced-reset-sources")).getAllByRole("listitem");
    expect(rows.map((row) => row.textContent)).toEqual([
      expect.stringMatching(/^TokenUsage.+post detected$/),
      "Codex Reset–nothing yet",
      expect.stringMatching(/^NextReset.+reset confirmed$/),
    ]);
    expect(screen.getByText(/Removing stops the trackers from recreating this entry/)).toBeInTheDocument();

    expect(screen.getByLabelText("Time not known yet")).toBeChecked();
    await user.click(screen.getByLabelText("Time not known yet"));
    await user.type(screen.getByLabelText("Expected reset"), "2099-11-15T18:00");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(saved).toHaveBeenCalledWith({ resetsAt: new Date("2099-11-15T18:00").toISOString(), comment: null, url: null }),
    );
  });

  it("stays open when the time is rejected", async () => {
    const user = userEvent.setup();
    server.use(
      http.put("/api/quota-reset-announcements/current", () =>
        HttpResponse.json(
          { error: { code: "announced_reset_time_passed", message: "The announced time must be in the future" } },
          { status: 400 },
        ),
      ),
    );
    const onClose = vi.fn();
    renderWithProviders(<AnnouncedResetDialog announcement={null} onClose={onClose} />);

    await user.type(screen.getByLabelText("Expected reset"), "2020-01-02T03:04");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBeEnabled());
    expect(onClose).not.toHaveBeenCalled();
  });

  it("removes the open announcement", async () => {
    const user = userEvent.setup();
    const removed = vi.fn();
    server.use(
      http.delete("/api/quota-reset-announcements/current", () => {
        removed();
        return HttpResponse.json({ announcements: [] });
      }),
    );
    const onClose = vi.fn();
    renderWithProviders(<AnnouncedResetDialog announcement={OPEN} onClose={onClose} />);

    await user.click(screen.getByRole("button", { name: "Remove" }));

    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(removed).toHaveBeenCalled();
  });
});
