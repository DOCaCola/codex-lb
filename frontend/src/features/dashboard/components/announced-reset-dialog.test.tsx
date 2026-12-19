import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it, vi } from "vitest";

import type { QuotaResetAnnouncement } from "@/features/accounts/quota-reset-announcements";
import { server } from "@/test/mocks/server";
import { renderWithProviders } from "@/test/utils";

import { AnnouncedResetDialog } from "./announced-reset-dialog";

const OPEN: QuotaResetAnnouncement = {
  id: "announcement-1",
  // Seconds are not part of the input, so only an unchanged time can keep them.
  resetsAt: "2020-01-02T03:04:30Z",
  comment: "Limits reset for everyone",
  url: "https://example.com/status/1",
  state: "overdue",
  accountsTotal: 3,
  accountsReset: 0,
  observations: [],
};

describe("AnnouncedResetDialog", () => {
  it("keeps the saved time of a passed announcement when only its comment changes", async () => {
    const user = userEvent.setup();
    const saved = vi.fn();
    server.use(
      http.put("/api/quota-reset-announcements/current", async ({ request }) => {
        saved(await request.json());
        return HttpResponse.json({ announcements: [] });
      }),
    );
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
