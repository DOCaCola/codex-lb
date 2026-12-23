import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it, vi } from "vitest";

import { server } from "@/test/mocks/server";
import { renderWithProviders } from "@/test/utils";
import type { VersionStatus, VersionUpdate } from "./api";
import { AntigravityVersionControls } from "./version-controls";

const build = (version: string): VersionStatus["builds"][number] => ({
  sha512: `sha-${version}`,
  version,
  changelist: `cl-${version}`,
  buildId: null,
  verifiedAt: "2026-12-01T00:00:00Z",
});

function serveVersion(overrides: Partial<VersionStatus> = {}) {
  const saved = vi.fn();
  let status: VersionStatus = {
    platform: "darwin_arm64",
    platforms: ["darwin_arm64", "linux_amd64"],
    effective: build("1.6.1"),
    pinnedSha512: null,
    builds: [build("1.6.1"), build("1.4.10")],
    lastCheckedAt: "2026-12-20T10:00:00Z",
    retryAt: null,
    error: null,
    ...overrides,
  };
  server.use(
    http.get("/api/antigravity-accounts/version", () => HttpResponse.json(status)),
    http.patch("/api/antigravity-accounts/version", async ({ request }) => {
      const body = (await request.json()) as VersionUpdate;
      saved(body);
      const pinned = status.builds.find((item) => item.sha512 === body.pinnedSha512) ?? null;
      status = { ...status, pinnedSha512: pinned?.sha512 ?? null, effective: pinned ?? status.builds[0]! };
      return HttpResponse.json(status);
    }),
  );
  return saved;
}

describe("AntigravityVersionControls", () => {
  it("pins a verified build and returns to the latest", async () => {
    const user = userEvent.setup();
    const saved = serveVersion();
    renderWithProviders(<AntigravityVersionControls readOnly={false} />);

    expect(await screen.findByText(/Effective: 1\.6\.1 \(cl cl-1\.6\.1\) · Following latest/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Follow latest" })).toBeDisabled();

    await user.click(screen.getByRole("combobox", { name: "Pinned Antigravity CLI build" }));
    await user.click(screen.getByRole("option", { name: "1.4.10 · cl cl-1.4.10" }));
    expect(await screen.findByText(/Effective: 1\.4\.10 .* · Pinned/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Follow latest" }));
    expect(await screen.findByText(/Following latest/)).toBeInTheDocument();
    expect(saved.mock.calls).toEqual([[{ pinnedSha512: "sha-1.4.10" }], [{ clearPin: true }]]);
  });

  it("changes the platform", async () => {
    const user = userEvent.setup();
    const saved = serveVersion();
    renderWithProviders(<AntigravityVersionControls readOnly={false} />);

    await waitFor(() => expect(screen.getByRole("combobox", { name: "Antigravity CLI platform" })).toBeEnabled());
    await user.click(screen.getByRole("combobox", { name: "Antigravity CLI platform" }));
    await user.click(screen.getByRole("option", { name: "linux_amd64" }));
    await waitFor(() => expect(saved).toHaveBeenCalledWith({ platform: "linux_amd64" }));
  });

  it("reports a failed check and stays read-only for guests", async () => {
    serveVersion({ effective: null, builds: [], lastCheckedAt: null, error: "CLI archive failed verification" });
    renderWithProviders(<AntigravityVersionControls readOnly />);

    expect(await screen.findByRole("alert")).toHaveTextContent("CLI archive failed verification");
    expect(screen.getByText(/No verified build/)).toHaveTextContent("Last checked: Never");
    for (const control of screen.getAllByRole("combobox")) expect(control).toBeDisabled();
    expect(screen.getByRole("button", { name: "Follow latest" })).toBeDisabled();
  });
});
