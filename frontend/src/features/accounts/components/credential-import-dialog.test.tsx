import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { CREDENTIAL_FILE_MAX_BYTES } from "@/features/accounts/credential-file";
import { CredentialImportDialog } from "./credential-import-dialog";

const props = () => ({
  provider: "antigravity" as const,
  open: true,
  onOpenChange: vi.fn(),
  importCredentials: vi.fn().mockResolvedValue({ id: "src_new" }),
  onImported: vi.fn(),
});
const jsonFile = (content: string) => new File([content], "credentials.json", { type: "application/json" });

describe("CredentialImportDialog", () => {
  it("imports a parsed file under the given name", async () => {
    const user = userEvent.setup();
    const callbacks = props();
    render(<CredentialImportDialog {...callbacks} acknowledgement="I accept the risk" />);

    const submit = screen.getByRole("button", { name: "Import" });
    await user.type(screen.getByLabelText("Account name"), " Work ");
    await user.upload(screen.getByLabelText("Credential file"), jsonFile('{"refresh_token":"token"}'));
    expect(screen.getByText("credentials.json")).toBeInTheDocument();
    expect(submit).toBeDisabled();
    await user.click(screen.getByLabelText("I accept the risk"));
    await user.click(submit);

    await vi.waitFor(() => expect(callbacks.onImported).toHaveBeenCalledWith("src_new"));
    expect(callbacks.importCredentials).toHaveBeenCalledWith("Work", { refresh_token: "token" });
    expect(callbacks.onOpenChange).toHaveBeenCalledWith(false);
  });

  it.each([
    ["not json", "The credential file must contain valid JSON."],
    [" ".repeat(CREDENTIAL_FILE_MAX_BYTES + 1), "The credential file exceeds 1 MB."],
  ])("rejects an unreadable file before sending it", async (content, message) => {
    const user = userEvent.setup();
    const callbacks = props();
    render(<CredentialImportDialog {...callbacks} reauth={{ name: "Work", identity: null }} />);

    await user.upload(screen.getByLabelText("Credential file"), jsonFile(content));
    await user.click(screen.getByRole("button", { name: "Import" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(callbacks.importCredentials).not.toHaveBeenCalled();
  });

  it("keeps the dialog open with the server's reason", async () => {
    const user = userEvent.setup();
    const callbacks = props();
    callbacks.importCredentials.mockRejectedValue(new Error("This Google account is already enrolled"));
    render(<CredentialImportDialog {...callbacks} reauth={{ name: "Work", identity: "me@example.com" }} />);

    await user.upload(screen.getByLabelText("Credential file"), jsonFile("{}"));
    await user.click(screen.getByRole("button", { name: "Import" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("This Google account is already enrolled");
    expect(callbacks.importCredentials).toHaveBeenCalledWith("Work", {});
    expect(callbacks.onOpenChange).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Import" })).toBeEnabled();
  });
});
