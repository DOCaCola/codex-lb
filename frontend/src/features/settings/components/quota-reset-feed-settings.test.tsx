import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it, vi } from "vitest";

import { QuotaResetFeedSettings } from "@/features/settings/components/quota-reset-feed-settings";
import { createQuotaResetFeeds } from "@/test/mocks/factories";
import { server } from "@/test/mocks/server";
import { renderWithProviders } from "@/test/utils";

describe("QuotaResetFeedSettings", () => {
  it("lists each tracker with its last check and credits the sources", async () => {
    const checkedAt = new Date().toISOString();
    const feeds = createQuotaResetFeeds().map((feed) => ({ ...feed, checkedAt, succeededAt: checkedAt }));
    feeds[2] = { ...feeds[2], error: "HTTP 503" };
    server.use(http.get("/api/settings/quota-reset-feeds", () => HttpResponse.json({ feeds })));
    renderWithProviders(<QuotaResetFeedSettings />);

    await waitFor(() => expect(screen.getAllByTestId("reset-feed")).toHaveLength(3));
    const rows = screen.getAllByTestId("reset-feed");
    expect(rows.map((row) => row.getAttribute("data-provider"))).toEqual(["tokenusage", "codexreset", "nextreset"]);
    expect(rows[0]).toHaveTextContent(/TokenUsage.+\d+ s ago$/);
    expect(rows[2]).toHaveTextContent(/last check failed$/);
    expect(within(rows[2]).getByTitle("HTTP 503")).toBeInTheDocument();
    expect(screen.getByRole("switch", { name: "Create entries from public trackers" })).toBeChecked();
    expect(screen.getByRole("link", { name: "Codex Reset" })).toHaveAttribute("href", "https://codex-reset.com");
  });

  it("switches one tracker, and all of them from the main switch", async () => {
    const user = userEvent.setup();
    const saved = vi.fn();
    let feeds = createQuotaResetFeeds();
    server.use(
      http.get("/api/settings/quota-reset-feeds", () => HttpResponse.json({ feeds })),
      http.put("/api/settings/quota-reset-feeds/:provider", async ({ params, request }) => {
        const body = (await request.json()) as { enabled: boolean };
        saved(params.provider, body);
        feeds = feeds.map((feed) => (feed.provider === params.provider ? { ...feed, enabled: body.enabled } : feed));
        return HttpResponse.json({ feeds });
      }),
    );
    renderWithProviders(<QuotaResetFeedSettings />);

    await user.click(await screen.findByRole("switch", { name: "NextReset" }));
    await waitFor(() => expect(screen.getByRole("switch", { name: "NextReset" })).not.toBeChecked());
    expect(saved.mock.calls).toEqual([["nextreset", { enabled: false }]]);
    expect(screen.getByRole("switch", { name: "Create entries from public trackers" })).toBeChecked();

    await user.click(screen.getByRole("switch", { name: "Create entries from public trackers" }));
    await waitFor(() => expect(screen.getByRole("switch", { name: "Create entries from public trackers" })).not.toBeChecked());
    expect(saved.mock.calls.slice(1)).toEqual([
      ["tokenusage", { enabled: false }],
      ["codexreset", { enabled: false }],
      ["nextreset", { enabled: false }],
    ]);
    expect(screen.getAllByTestId("reset-feed")[0]).toHaveTextContent(/off$/);
  });

  it("is read-only without the permission to change operations", async () => {
    renderWithProviders(<QuotaResetFeedSettings disabled />);

    await waitFor(() => expect(screen.getAllByTestId("reset-feed")).toHaveLength(3));
    for (const control of screen.getAllByRole("switch")) expect(control).toBeDisabled();
  });
});
