import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it, vi } from "vitest";

import { server } from "@/test/mocks/server";
import { renderWithProviders } from "@/test/utils";
import { OpenAIApiAccountControls } from "./account-controls";
import type { OpenAIApiAccount } from "./api";
import { createOpenAIApiAccount } from "./test-fixtures";

vi.mock("./account-detail", () => ({
  OpenAIApiAccountDetail: (props: { onKey: () => void; onCredit: () => void; onDelete: () => void }) => (
    <>
      <button onClick={props.onKey}>Replace key</button>
      <button onClick={props.onCredit}>Edit credit</button>
      <button onClick={props.onDelete}>Delete</button>
    </>
  ),
}));

function renderControls(account: OpenAIApiAccount | null) {
  const requests = vi.fn();
  const onCreated = vi.fn();
  const record = async ({ request }: { request: Request }) => {
    requests(request.method, new URL(request.url).pathname, request.method === "DELETE" ? null : await request.json());
    return request.method === "DELETE"
      ? new HttpResponse(null, { status: 204 })
      : HttpResponse.json(account ?? createOpenAIApiAccount({ id: "src_new" }));
  };
  server.use(
    http.post("/api/openai-api-accounts", record),
    http.patch("/api/openai-api-accounts/:id", record),
    http.delete("/api/openai-api-accounts/:id", record),
  );
  renderWithProviders(
    <OpenAIApiAccountControls account={account} onCreated={onCreated}>
      {({ onAdd, detail }) => (
        <>
          <button onClick={onAdd}>Add</button>
          {detail}
        </>
      )}
    </OpenAIApiAccountControls>,
  );
  return { requests, onCreated };
}

describe("OpenAIApiAccountControls", () => {
  it("adds an account and sends only the credit fields that were filled in", async () => {
    const user = userEvent.setup();
    const { requests, onCreated } = renderControls(null);

    await user.click(screen.getByRole("button", { name: "Add" }));
    expect(screen.getByRole("button", { name: "Add account" })).toBeDisabled();
    await user.type(screen.getByLabelText("Name"), "Platform");
    await user.type(screen.getByLabelText("API key"), "sk-test");
    await user.type(screen.getByLabelText("Monthly credit (USD, optional)"), "200");
    await user.click(screen.getByRole("button", { name: "Add account" }));

    await waitFor(() => expect(onCreated).toHaveBeenCalledWith("src_new"));
    expect(requests.mock.calls).toEqual([
      ["POST", "/api/openai-api-accounts", { name: "Platform", apiKey: "sk-test", monthlyCreditUsd: 200 }],
    ]);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("replaces the key and clears the credit as separate updates", async () => {
    const user = userEvent.setup();
    const { requests } = renderControls(createOpenAIApiAccount());

    await user.click(screen.getByRole("button", { name: "Replace key" }));
    await user.type(screen.getByLabelText("API key"), "sk-next");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "Edit credit" }));
    expect(screen.getByLabelText("Monthly credit (USD, optional)")).toHaveValue(50);
    await user.clear(screen.getByLabelText("Monthly credit (USD, optional)"));
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

    const path = "/api/openai-api-accounts/src_platform";
    expect(requests.mock.calls).toEqual([
      ["PATCH", path, { apiKey: "sk-next" }],
      ["PATCH", path, { monthlyCreditUsd: null, creditRenewsOn: 1 }],
    ]);
  });

  it("keeps the form open with the server's reason", async () => {
    const user = userEvent.setup();
    const { onCreated } = renderControls(null);
    server.use(
      http.post("/api/openai-api-accounts", () =>
        HttpResponse.json({ error: { code: "invalid_key", message: "OpenAI rejected the key" } }, { status: 400 }),
      ),
    );

    await user.click(screen.getByRole("button", { name: "Add" }));
    await user.type(screen.getByLabelText("Name"), "Platform");
    await user.type(screen.getByLabelText("API key"), "sk-bad");
    await user.click(screen.getByRole("button", { name: "Add account" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("OpenAI rejected the key");
    expect(screen.getByLabelText("API key")).toHaveValue("sk-bad");
    expect(onCreated).not.toHaveBeenCalled();
  });

  it("deletes only after confirmation", async () => {
    const user = userEvent.setup();
    const { requests } = renderControls(createOpenAIApiAccount());

    await user.click(screen.getByRole("button", { name: "Delete" }));
    const confirmation = await screen.findByRole("alertdialog");
    expect(requests).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(confirmation).not.toBeInTheDocument());
    expect(requests.mock.calls).toEqual([["DELETE", "/api/openai-api-accounts/src_platform", null]]);
  });
});
