import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it, vi } from "vitest";

import { server } from "@/test/mocks/server";
import { renderWithProviders } from "@/test/utils";
import { OpenRouterAccountControls } from "./account-controls";
import type { OpenRouterAccount } from "./api";
import { createOpenRouterAccount } from "./test-fixtures";

vi.mock("./account-detail", () => ({
  OpenRouterAccountDetail: ({ onEdit }: { onEdit: () => void }) => <button onClick={onEdit}>Edit keys</button>,
}));

function renderControls(account: OpenRouterAccount | null) {
  const requests = vi.fn();
  const onCreated = vi.fn();
  const record = async ({ request }: { request: Request }) => {
    requests(request.method, new URL(request.url).pathname, await request.json());
    return HttpResponse.json(account ?? createOpenRouterAccount({ id: "src_new" }));
  };
  server.use(
    http.post("/api/openrouter-accounts", record),
    http.patch("/api/openrouter-accounts/:id", record),
  );
  renderWithProviders(
    <OpenRouterAccountControls account={account} onCreated={onCreated}>
      {({ onAdd, detail }) => (
        <>
          <button onClick={onAdd}>Add</button>
          {detail}
        </>
      )}
    </OpenRouterAccountControls>,
  );
  return { requests, onCreated };
}

describe("OpenRouterAccountControls", () => {
  it("adds an account without an empty management key", async () => {
    const user = userEvent.setup();
    const { requests, onCreated } = renderControls(null);

    await user.click(screen.getByRole("button", { name: "Add" }));
    await user.type(screen.getByLabelText("Name"), "Research");
    await user.type(screen.getByLabelText("Inference API key"), "sk-or-test");
    await user.click(screen.getByRole("button", { name: "Save account" }));

    await waitFor(() => expect(onCreated).toHaveBeenCalledWith("src_new"));
    expect(requests.mock.calls).toEqual([
      ["POST", "/api/openrouter-accounts", { name: "Research", apiKey: "sk-or-test" }],
    ]);
  });

  it("removes the management key and keeps the inference key", async () => {
    const user = userEvent.setup();
    const { requests } = renderControls(createOpenRouterAccount());

    await user.click(screen.getByRole("button", { name: "Edit keys" }));
    await user.click(screen.getByLabelText("Remove management key"));
    expect(screen.getByLabelText("Management API key (optional)")).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Save account" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(requests.mock.calls).toEqual([
      ["PATCH", "/api/openrouter-accounts/src_research", { name: "Research", managementKey: null }],
    ]);
  });
});
