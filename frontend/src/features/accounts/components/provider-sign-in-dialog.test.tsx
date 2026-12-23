import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ProviderSignInDialog, type SignInFlow } from "./provider-sign-in-dialog";

const flow = (state: string): SignInFlow => ({
  state,
  authorizationUrl: `https://accounts.example.com/auth?state=${state}`,
  expiresAt: new Date(Date.now() + 15 * 60_000).toISOString(),
});

const props = () => ({
  provider: "antigravity" as const,
  open: true,
  onOpenChange: vi.fn(),
  start: vi.fn().mockResolvedValue(flow("first")),
  complete: vi.fn().mockResolvedValue({ id: "src_new", name: "Work" }),
  onConnected: vi.fn(),
});

describe("ProviderSignInDialog", () => {
  it("signs a named account in with the pasted callback", async () => {
    const user = userEvent.setup();
    const callbacks = props();
    render(<ProviderSignInDialog {...callbacks} acknowledgement="I accept the risk" />);

    const start = screen.getByRole("button", { name: "Start sign-in" });
    await user.type(screen.getByLabelText("Account name"), "  Work ");
    expect(start).toBeDisabled();
    await user.click(screen.getByLabelText("I accept the risk"));
    await user.click(start);

    expect(callbacks.start).toHaveBeenCalledWith("Work");
    expect(await screen.findByRole("link", { name: "Open sign-in page" })).toHaveAttribute(
      "href",
      "https://accounts.example.com/auth?state=first",
    );
    expect(screen.getByText(/link expires in/)).toBeInTheDocument();
    await user.type(screen.getByLabelText("Callback URL or authorization code"), " the-code {Enter}");

    expect(await screen.findByText("Work is connected.")).toBeInTheDocument();
    expect(callbacks.complete).toHaveBeenCalledWith(expect.objectContaining({ state: "first" }), "the-code");
    expect(callbacks.onConnected).toHaveBeenCalledWith("src_new");
  });

  it("submits a code against the refreshed link", async () => {
    const user = userEvent.setup();
    const callbacks = props();
    callbacks.start.mockResolvedValueOnce(flow("first")).mockResolvedValueOnce(flow("second"));
    render(<ProviderSignInDialog {...callbacks} reauth={{ name: "Work", identity: "me@example.com" }} />);

    expect(screen.getByRole("dialog", { name: /Re-authenticate Work/ })).toHaveTextContent("me@example.com");
    expect(screen.queryByLabelText("Account name")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Start sign-in" }));
    await user.click(await screen.findByRole("button", { name: "Refresh link" }));
    await vi.waitFor(() =>
      expect(screen.getByRole("link", { name: "Open sign-in page" })).toHaveAttribute(
        "href",
        expect.stringContaining("state=second"),
      ),
    );
    await user.type(screen.getByLabelText("Callback URL or authorization code"), "code{Enter}");

    await vi.waitFor(() =>
      expect(callbacks.complete).toHaveBeenCalledWith(expect.objectContaining({ state: "second" }), "code"),
    );
    expect(callbacks.start.mock.calls).toEqual([["Work"], ["Work"]]);
  });

  it("explains a refused sign-in and starts over", async () => {
    const user = userEvent.setup();
    const callbacks = props();
    callbacks.complete.mockRejectedValueOnce(new Error("OAuth state does not match"));
    render(<ProviderSignInDialog {...callbacks} />);

    await user.type(screen.getByLabelText("Account name"), "Work");
    await user.click(screen.getByRole("button", { name: "Start sign-in" }));
    await user.type(await screen.findByLabelText("Callback URL or authorization code"), "code{Enter}");

    expect(await screen.findByRole("alert")).toHaveTextContent("OAuth state does not match");
    expect(callbacks.onConnected).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(screen.getByLabelText("Account name")).toHaveValue("Work");
  });
});
