import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { HttpResponse, http } from "msw";

import { useAuthStore } from "@/features/auth/hooks/use-auth";
import { usePrivacyStore } from "@/hooks/use-privacy";
import { ADMIN_PERMISSIONS, OPERATOR_PERMISSIONS, createConversationDetails, createRequestLogEntry } from "@/test/mocks/factories";
import { server } from "@/test/mocks/server";
import { renderWithProviders } from "@/test/utils";
import { RecentRequestsTable } from "@/features/dashboard/components/recent-requests-table";
import { formatGenerationSpeed } from "@/features/dashboard/generation-speed";
import {
  ALL_REQUEST_LOG_COLUMNS,
  MAX_REQUEST_LOG_COLUMN_WIDTH,
  MIN_REQUEST_LOG_COLUMN_WIDTH,
  REQUEST_LOG_COLUMN_WIDTH_STEP,
} from "@/features/dashboard/request-log-columns";
import type { RequestLog } from "@/features/dashboard/schemas";

const ISO = "2026-01-01T12:00:00+00:00";

it("highlights only rows that just arrived", () => {
  const old = createRequestLogEntry({ requestId: "old", model: "model-old" });
  const { rerender } = render(
    <RecentRequestsTable {...PAGINATION_PROPS} accounts={[]} liveContextKey="k" requests={[old]} />,
  );
  expect(screen.getByTitle("model-old").closest("tr")).not.toHaveClass("request-log-row-arrived");

  rerender(<RecentRequestsTable {...PAGINATION_PROPS} accounts={[]} liveContextKey="k" requests={[
    createRequestLogEntry({ requestId: "new", model: "model-new" }),
    old,
  ]} />);
  expect(screen.getByTitle("model-new").closest("tr")).toHaveClass("request-log-row-arrived");
  expect(screen.getByTitle("model-old").closest("tr")).not.toHaveClass("request-log-row-arrived");
});

it("returns the pane to its first row when the page changes", () => {
  const rows = [createRequestLogEntry({ requestId: "row" })];
  const { rerender } = render(<RecentRequestsTable {...PAGINATION_PROPS} accounts={[]} requests={rows} />);
  const region = screen.getByTestId("log-table-scroll-region");
  region.scrollTop = 120;

  rerender(<RecentRequestsTable {...PAGINATION_PROPS} accounts={[]} requests={rows} />);
  expect(region.scrollTop).toBe(120);

  rerender(<RecentRequestsTable {...PAGINATION_PROPS} scrollKey="next-page" accounts={[]} requests={rows} />);
  expect(region.scrollTop).toBe(0);
});

it("keeps arrivals out of a scrolled reader's way and offers a jump back to them", () => {
  const old = createRequestLogEntry({ id: 1, requestId: "old" });
  const { rerender } = render(
    <RecentRequestsTable {...PAGINATION_PROPS} accounts={[]} liveContextKey="k" requests={[old]} />,
  );
  const region = screen.getByTestId("log-table-scroll-region");
  region.scrollTop = 200;
  fireEvent.scroll(region);

  rerender(<RecentRequestsTable {...PAGINATION_PROPS} accounts={[]} liveContextKey="k" requests={[
    createRequestLogEntry({ id: 3, requestId: "newer" }),
    createRequestLogEntry({ id: 2, requestId: "new" }),
    old,
  ]} />);

  const pill = screen.getByRole("button", { name: "2 new requests" });
  const scrollTo = vi.fn();
  region.scrollTo = scrollTo;
  fireEvent.click(pill);
  expect(scrollTo).toHaveBeenCalledWith({ top: 0, behavior: "smooth" });

  region.scrollTop = 0;
  fireEvent.scroll(region);
  expect(screen.queryByRole("button", { name: /new request/ })).not.toBeInTheDocument();
});

it("shows arrivals in place without a jump button while the reader is at the top", () => {
  const old = createRequestLogEntry({ id: 1, requestId: "old" });
  const { rerender } = render(
    <RecentRequestsTable {...PAGINATION_PROPS} accounts={[]} liveContextKey="k" requests={[old]} />,
  );

  rerender(<RecentRequestsTable {...PAGINATION_PROPS} accounts={[]} liveContextKey="k" requests={[
    createRequestLogEntry({ id: 2, requestId: "new" }),
    old,
  ]} />);

  expect(screen.queryByRole("button", { name: /new request/ })).not.toBeInTheDocument();
  expect(screen.getAllByRole("row")).toHaveLength(3);
});

it("keeps retried rows that share a request ID in server order", () => {
  const attempt = createRequestLogEntry({ id: 1, requestId: "req_retry", model: "model-attempt" });
  const retry = createRequestLogEntry({ id: 2, requestId: "req_retry", model: "model-retry" });
  const { rerender } = render(
    <RecentRequestsTable {...PAGINATION_PROPS} accounts={[]} liveContextKey="k" requests={[retry, attempt]} />,
  );

  rerender(<RecentRequestsTable {...PAGINATION_PROPS} accounts={[]} liveContextKey="k" requests={[
    createRequestLogEntry({ id: 3, requestId: "req_new", model: "model-new" }),
    retry,
  ]} />);

  const models = screen.getAllByRole("row").slice(1).map((row) => within(row).queryByTitle(/^model-/)?.getAttribute("title"));
  expect(models).toEqual(["model-new", "model-retry"]);
});

it("shows operation and workload in the existing model-cell label area", () => {
  render(<RecentRequestsTable {...PAGINATION_PROPS} accounts={[]} requests={[
    createRequestLogEntry({ requestId: "search", model: "", requestOperation: "web_search", tokens: null, costUsd: null }),
    createRequestLogEntry({ requestId: "warm", requestOperation: "responses", requestKind: "warmup" }),
    createRequestLogEntry({ requestId: "count", requestOperation: "count_tokens", requestKind: "count_tokens" }),
  ]} />);
  expect(screen.getByText("Web search")).toBeInTheDocument();
  expect(screen.getByText("Warmup")).toBeInTheDocument();
  expect(screen.getByText("Token count")).toBeInTheDocument();
  expect(screen.queryByRole("columnheader", { name: "Type" })).not.toBeInTheDocument();
  expect(screen.getAllByRole("columnheader")).toHaveLength(ALL_REQUEST_LOG_COLUMNS.length);
  const cell = screen.getByText("Web search").closest("td");
  expect(cell).toHaveTextContent("--");
});

it("shows the requested slug and served model in redirected rows", () => {
  render(
    <RecentRequestsTable {...PAGINATION_PROPS} accounts={[]} requests={[
      createRequestLogEntry({ requestedModel: "retired/model", model: "gpt-5.5", reasoningEffort: "high" }),
    ]} />,
  );
  const cell = screen.getByTitle("retired/model → gpt-5.5");
  expect(cell).toHaveTextContent("retired/model → GPT 5.5 high");
});

it.each([
  ["responses", "gpt-6-astra", "Responses"],
  ["responses", "anthropic/claude-opus-5-5", "Responses"],
  ["messages", "anthropic/claude-opus-5-5", "Messages"],
] as const)("hides ordinary %s labels for %s but retains details", (operation, model, label) => {
  render(<RecentRequestsTable {...PAGINATION_PROPS} accounts={[]} requests={[
    createRequestLogEntry({ model, requestOperation: operation, requestKind: "normal" }),
  ]} />);
  const modelCell = screen.getByTitle(model).closest("td");
  expect(modelCell?.querySelector(".mt-1")).toBeNull();
  expect(screen.queryByText(label)).not.toBeInTheDocument();
  const dialog = openRequestDetails();
  expect(within(dialog).getByText(label)).toBeInTheDocument();
});

it("retains special events and Messages prewarm without standard operation noise", () => {
  render(<RecentRequestsTable {...PAGINATION_PROPS} accounts={[]} requests={[
    createRequestLogEntry({ requestId: "compact", requestOperation: "compaction", requestKind: "normal" }),
    createRequestLogEntry({ requestId: "handoff", requestOperation: "checkpoint_handoff", requestKind: "normal" }),
    createRequestLogEntry({ requestId: "prewarm", requestOperation: "messages", requestKind: "prewarm" }),
  ]} />);
  expect(screen.getByText("Compaction")).toBeInTheDocument();
  expect(screen.getByText("Checkpoint handoff")).toBeInTheDocument();
  expect(screen.getByText("Prewarm")).toBeInTheDocument();
  expect(screen.queryByText("Messages")).not.toBeInTheDocument();
});
const NULL_FAILURE_METADATA = {
  failurePhase: null,
  failureDetail: null,
  failureExceptionType: null,
  upstreamStatusCode: null,
  upstreamErrorCode: null,
  bridgeStage: null,
};
const NULL_USERAGENT_METADATA = {
  useragent: null,
  useragentGroup: null,
  clientIp: null,
};

const { toastSuccess, toastError } = vi.hoisted(() => ({
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
}));
const originalClipboard = Object.getOwnPropertyDescriptor(navigator, "clipboard");
const originalIsSecureContext = Object.getOwnPropertyDescriptor(window, "isSecureContext");

vi.mock("sonner", () => ({
  toast: {
    success: toastSuccess,
    error: toastError,
  },
}));

vi.mock("@/features/conversation-archive/components/request-archive-panel", () => ({
  RequestArchivePanel: ({ requestId }: { requestId: string }) => (
    <div data-testid="request-archive-panel">Archive for {requestId}</div>
  ),
}));

const PAGINATION_PROPS = {
  total: 1,
  limit: 25,
  offset: 0,
  hasMore: false,
  scrollKey: "page",
  onLimitChange: vi.fn(),
  onOffsetChange: vi.fn(),
};

const LAYOUT_REQUEST = {
  id: 1,
  requestedAt: ISO,
  accountId: "acc-layout",
  planType: "plus",
  apiKeyName: "Layout Key",
  apiKeyId: "key-layout",
  requestId: "req-layout",
  conversationId: null,
  requestKind: "normal",
  model: "gpt-5.1",
  requestedModel: null,
  source: null,
  serviceTier: null,
  requestedServiceTier: null,
  actualServiceTier: null,
  transport: "http",
  upstreamTransport: "http",
  status: "ok",
  errorCode: null,
  errorMessage: null,
  ...NULL_FAILURE_METADATA,
  ...NULL_USERAGENT_METADATA,
  tokens: 1200,
  inputTokens: 1000,
  outputTokens: 200,
  outputTokensRaw: 200,
  reasoningTokens: 0,
  latencyFirstTokenMs: 200,
  latencyQueueMs: null,
  cachedInputTokens: 0,
  cacheCreationTokens: null,
  cacheCreation5mTokens: null,
  cacheCreation1hTokens: null,
  reasoningEffort: null,
  upstreamReasoningEffort: null,
  upstreamThinkingMode: null,
  upstreamThinkingBudgetTokens: null,
  costUsd: 0.01,
  costProvenance: null,
  costBreakdown: null,
  latencyMs: 1000,
} satisfies RequestLog;

function openRequestDetails() {
  fireEvent.click(screen.getByRole("button", { name: "View Details" }));
  return screen.getByRole("dialog");
}

describe("Provider identity and readable models", () => {
  it("uses catalog display names with native exact-ID tooltips", () => {
    const id = "openrouter/z-ai/glm-5.3-flash";
    render(<RecentRequestsTable {...PAGINATION_PROPS} accounts={[]} models={[{ id, name: "Z.ai: GLM 5.3 Flash" }]}
      requests={[createRequestLogEntry({ model: id, reasoningEffort: "high", serviceTier: "priority" })]} />);
    const label = screen.getByTitle(id);
    expect(label.textContent).toBe("Z.ai: GLM 5.3 Flash high ");
    expect(within(label).getByText("high")).toHaveClass("text-muted-foreground");
    expect(within(label).getByRole("img", { name: "Fast" })).toHaveClass("text-muted-foreground");
    expect(label).toHaveAttribute("title", id);
    expect(label).not.toHaveClass("font-mono");
    expect(screen.queryByText(id)).not.toBeInTheDocument();
  });

  it.each([
    ["medium", "default", "medium", null],
    ["medium", "priority", "medium", "Fast"],
    [null, "auto", null, null],
    [null, "ultrafast", null, "Ultrafast"],
    ["high", null, "high", null],
    [null, null, null, null],
    ["", "flex", "Flex", null],
  ])("renders effort %s and billable tier %s as muted metadata", (effort, tier, text, mark) => {
    const id = "gpt-6.1-sol";
    render(<RecentRequestsTable {...PAGINATION_PROPS} accounts={[]}
      models={[{ id, name: "GPT-6.1-Sol" }]}
      requests={[createRequestLogEntry({ model: id, reasoningEffort: effort, serviceTier: tier })]} />);
    const label = screen.getByTitle(id);
    expect(label.textContent).toBe(`GPT-6.1-Sol${text ? ` ${text}` : ""}${mark ? " " : ""}`);
    expect(label.textContent).not.toMatch(/[()]/);
    if (text) expect(within(label).getByText(text)).toHaveClass("text-muted-foreground");
    if (mark) expect(within(label).getByRole("img", { name: mark })).toHaveClass("text-muted-foreground");
    else expect(within(label).queryByRole("img")).toBeNull();
    if (!text && !mark) expect(label.querySelector(".text-muted-foreground")).toBeNull();
  });

  it("shows the billable tier rather than an unproven upstream echo", () => {
    render(<RecentRequestsTable {...PAGINATION_PROPS} accounts={[]}
      requests={[createRequestLogEntry({ model: "gpt-6.1-sol", reasoningEffort: "medium", serviceTier: "priority", requestedServiceTier: "priority", actualServiceTier: "default" })]} />);
    expect(within(screen.getByTitle("gpt-6.1-sol")).getByRole("img", { name: "Fast" })).toBeInTheDocument();
    expect(screen.queryByText(/requested/)).not.toBeInTheDocument();
  });

  it("notes a request billed below its requested tier", () => {
    render(<RecentRequestsTable {...PAGINATION_PROPS} accounts={[]}
      requests={[createRequestLogEntry({ model: "gpt-6.1-sol", serviceTier: "flex", requestedServiceTier: "priority", actualServiceTier: "flex" })]} />);
    expect(screen.getByText(/Fast requested · billed Flex$/)).toHaveClass("text-muted-foreground");
  });

  it.each([
    [null, null, "native", "codex"],
    ["openrouter", "or-source", null, "openrouter"],
    ["claude", "claude-source", null, "claude"],
    ["openai_compatible", "custom-source", null, "openai_compatible"],
    [null, null, null, null],
  ])("uses log provenance %s/%s rather than model vendor", (kind, sourceId, accountId, provider) => {
    const { container } = render(<RecentRequestsTable {...PAGINATION_PROPS} accounts={[]}
      requests={[createRequestLogEntry({ model: "openai/gpt-6-astra", modelSourceKind: kind, modelSourceId: sourceId, accountId })]} />);
    const mark = container.querySelector("tbody img");
    if (provider) expect(mark).toHaveAttribute("data-provider", provider);
    else expect(mark).toBeNull();
  });

  it("paints account logos in their account colour", () => {
    const { container } = render(<RecentRequestsTable {...PAGINATION_PROPS} accounts={[]}
      accountColors={{ accounts: new Map([["native", "#3b82f6"]]), modelSources: new Map([["claude-source", "#ec4899"]]) }}
      requests={[
        createRequestLogEntry({ requestId: "native-request", accountId: "native", modelSourceKind: null, modelSourceId: null }),
        createRequestLogEntry({ requestId: "claude-request", accountId: null, modelSourceKind: "claude", modelSourceId: "claude-source" }),
      ]} />);
    const logos = [...container.querySelectorAll<HTMLElement>("tbody [data-provider]")];
    expect(logos.map((logo) => [logo.dataset.provider, logo.style.backgroundColor])).toEqual([
      ["codex", "rgb(59, 130, 246)"],
      ["claude", "rgb(236, 72, 153)"],
    ]);
  });
});

describe("plan badge colors", () => {
  it("gives all known plan keys their own colors in both themes", () => {
    const plans = [
      "free", "plus", "prolite", "pro", "promax", "team", "business", "enterprise", "edu",
      "max", "ultra", "unknown",
      "guest", "go", "free_workspace", "education", "quorum", "k12",
    ];
    const { container } = render(<RecentRequestsTable {...PAGINATION_PROPS} accounts={[]} requests={
      plans.map((planType, id) => createRequestLogEntry({ id, requestId: `plan-${id}`, planType }))
    } />);
    const badges = [...container.querySelectorAll<HTMLElement>(".plan-badge")];
    expect(badges).toHaveLength(plans.length);
    for (const theme of ["light", "dark"]) {
      for (const token of ["text", "background", "border"]) {
        const colors = badges.map(badge => badge.style.getPropertyValue(`--plan-${theme}-${token}`));
        expect(colors).not.toContain("");
        expect(new Set(colors).size).toBe(plans.length);
      }
    }
  });

  it("shares normalized plan colors across providers and separates unknown from Free", () => {
    const { container } = render(<RecentRequestsTable {...PAGINATION_PROPS} accounts={[]} requests={[
      createRequestLogEntry({ id: 1, requestId: "native", planType: " PRO " }),
      createRequestLogEntry({ id: 2, requestId: "claude", planType: "pro", modelSourceKind: "claude" }),
      createRequestLogEntry({ id: 3, requestId: "unknown", planType: "unknown", modelSourceKind: "claude" }),
      createRequestLogEntry({ id: 4, requestId: "new", planType: "future_tier" }),
      createRequestLogEntry({ id: 5, requestId: "free", planType: "free" }),
    ]} />);
    const badges = [...container.querySelectorAll<HTMLElement>(".plan-badge")];
    expect(badges.map(badge => badge.textContent)).toEqual(["Pro 200", "Pro", "Unknown plan", "Future tier", "Free"]);
    expect(badges[0].style.cssText).toBe(badges[1].style.cssText);
    expect(badges[2].style.cssText).toBe(badges[3].style.cssText);
    expect(badges[2].style.cssText).not.toBe(badges[4].style.cssText);
  });

  it("names Codex plans the way the Codex client does", () => {
    const { container } = render(<RecentRequestsTable {...PAGINATION_PROPS} accounts={[]} requests={[
      createRequestLogEntry({ id: 1, requestId: "lite", planType: "prolite" }),
      createRequestLogEntry({ id: 2, requestId: "pro", planType: "pro" }),
      createRequestLogEntry({ id: 3, requestId: "max", planType: "promax" }),
      createRequestLogEntry({ id: 4, requestId: "team", planType: "team" }),
      createRequestLogEntry({ id: 5, requestId: "premium", planType: "self_serve_business_prolite" }),
    ]} />);
    const badges = [...container.querySelectorAll<HTMLElement>(".plan-badge")];
    expect(badges.map(badge => badge.textContent)).toEqual(["Pro 100", "Pro 200", "Pro 500", "Business", "Business Premium"]);
  });

  it.each([null, "", "  "])("keeps a missing snapshot %j unbadged", planType => {
    render(<RecentRequestsTable {...PAGINATION_PROPS} accounts={[]} requests={[
      createRequestLogEntry({ planType }),
    ]} />);
    const columns = screen.getAllByRole("columnheader");
    const planColumn = columns.findIndex(column => column.textContent === "Plan");
    expect(planColumn).toBeGreaterThanOrEqual(0);
    const cell = within(screen.getAllByRole("row")[1]).getAllByRole("cell")[planColumn];
    expect(cell).toHaveTextContent(/^--$/);
    expect(cell.querySelector("[data-slot=badge]")).toBeNull();
  });
});

describe("Claude subscription snapshots", () => {
  it.each([ ["ultra", "Ultra"], ["max", "Max"], ["unknown", "Unknown plan"] ])(
    "shows %s consistently in request table and details", (planType, label) => {
      render(<RecentRequestsTable accounts={[]} requests={[
        createRequestLogEntry({ modelSourceKind: "claude", modelSourceName: "Claude account", planType }),
      ]} {...PAGINATION_PROPS} />);
      expect(screen.getByText(label)).toBeVisible();
      expect(within(openRequestDetails()).getByText(label)).toBeVisible();
    },
  );

  it("does not infer a plan for historical rows without a snapshot", () => {
    render(<RecentRequestsTable accounts={[]} requests={[
      createRequestLogEntry({ modelSourceKind: "claude", planType: null }),
    ]} {...PAGINATION_PROPS} />);
    expect(screen.queryByText("Unknown plan")).not.toBeInTheDocument();
    const dialog = openRequestDetails();
    expect(within(dialog).getByText("Plan").closest("div.space-y-1")).toHaveTextContent("—");
  });
});

describe("native generation speed", () => {
  it("ends the generation window at the upstream terminal, not the log write", () => {
    expect(formatGenerationSpeed({
      ...LAYOUT_REQUEST, modelSourceKind: null,
      latencyMs: 4500, latencyFirstTokenMs: 500, latencyUpstreamTerminalMs: 1500, outputTokensRaw: 140, reasoningTokens: 40,
    })).toBe("100.0");
  });

  it("keeps the only recorded end for rows logged before the terminal was stored", () => {
    expect(formatGenerationSpeed({
      ...LAYOUT_REQUEST, modelSourceKind: null,
      latencyMs: 4500, latencyFirstTokenMs: 500, latencyUpstreamTerminalMs: null, outputTokensRaw: 140, reasoningTokens: 40,
    })).toBe("25.0");
  });
});

describe.each(["openrouter", "claude"] as const)("%s gateway metrics", (sourceKind) => {
  it.each([null, 40])("uses total output and marks generation TPS estimated with reasoning %s", (reasoningTokens) => {
    expect(formatGenerationSpeed({
      ...LAYOUT_REQUEST, modelSourceKind: sourceKind,
      latencyMs: 2500, latencyFirstTokenMs: 500, outputTokensRaw: 100, reasoningTokens,
    })).toBe("≈50.0");
  });

  it("includes a one-second window", () => {
    expect(formatGenerationSpeed({
      ...LAYOUT_REQUEST, modelSourceKind: sourceKind,
      latencyMs: 1500, latencyFirstTokenMs: 500, outputTokensRaw: 100,
    })).toBe("≈100.0");
  });

  it.each([
    { latencyMs: 1000, latencyFirstTokenMs: 500 },
    { latencyMs: 1499, latencyFirstTokenMs: 500 },
    { latencyMs: 6713, latencyFirstTokenMs: 6690, outputTokensRaw: 578 },
    { latencyFirstTokenMs: null },
    { latencyFirstTokenMs: -1 },
    { outputTokensRaw: null },
    { outputTokensRaw: 0 },
    { status: "error" },
    { status: "cancelled" },
  ])("omits unmeasurable/unsuccessful TPS: %j", (override) => {
    expect(formatGenerationSpeed({
      ...LAYOUT_REQUEST, modelSourceKind: sourceKind,
      latencyMs: 2500, latencyFirstTokenMs: 500, ...override,
    })).toBeNull();
  });

  it("shows the same estimated rate and explanation in the row and details", () => {
    render(<RecentRequestsTable accounts={[]} requests={[{
      ...LAYOUT_REQUEST, modelSourceKind: sourceKind,
      latencyMs: 2500, latencyFirstTokenMs: 500, outputTokensRaw: 100,
    }]} {...PAGINATION_PROPS} />);
    const rate = screen.getByText("≈50.0");
    expect(rate).toHaveAttribute("title", expect.stringContaining("generation windows under one second"));
    const dialog = openRequestDetails();
    expect(within(dialog).getByText("≈50.0").closest("div.space-y-1"))
      .toHaveAttribute("title", expect.stringContaining("including reasoning"));
  });

  it("keeps burst timing and tokens visible without the inflated rate", () => {
    render(<RecentRequestsTable accounts={[]} requests={[{
      ...LAYOUT_REQUEST, modelSourceKind: sourceKind,
      latencyMs: 6713, latencyFirstTokenMs: 6690, outputTokensRaw: 578,
    }]} {...PAGINATION_PROPS} />);
    expect(screen.queryByText(/25130/)).not.toBeInTheDocument();
    const dialog = openRequestDetails();
    expect(within(dialog).getByText("TPS").closest("div.space-y-1"))
      .toHaveTextContent("—");
    expect(within(dialog).getByText("TTFT").closest("div.space-y-1"))
      .not.toHaveTextContent("—");
  });

  it("labels compatible upstream transport HTTP", () => {
    render(<RecentRequestsTable
      accounts={[]}
      requests={[{ ...LAYOUT_REQUEST, upstreamTransport: "openai_compatible_http" }]}
      {...PAGINATION_PROPS}
    />);
    expect(screen.getByText("Up HTTP")).toBeInTheDocument();
    expect(screen.queryByText(/openai_compatible_http/)).not.toBeInTheDocument();
  });
});

describe("Claude accounting presentation", () => {
  it("keeps cache-write tokens and thinking mode visible with unknown price", () => {
    render(<RecentRequestsTable {...PAGINATION_PROPS} accounts={[]} requests={[{
      ...LAYOUT_REQUEST,
      model: "anthropic/claude-haiku-4-5-20251001",
      modelSourceKind: "claude",
      latencyMs: 3000,
      latencyFirstTokenMs: 1000,
      inputTokens: 1000,
      outputTokens: 100,
      tokens: 1100,
      cachedInputTokens: 200,
      cacheCreationTokens: 300,
      cacheCreation5mTokens: 200,
      cacheCreation1hTokens: 100,
      reasoningTokens: null,
      reasoningEffort: "medium",
      upstreamThinkingMode: "enabled",
      upstreamThinkingBudgetTokens: 8192,
      costUsd: null,
    }]} />);
    expect(screen.getByText("--")).toBeInTheDocument();
    const dialog = openRequestDetails();
    expect(dialog).toHaveTextContent("500 Input");
    expect(dialog).toHaveTextContent("200 Cached");
    expect(dialog).toHaveTextContent("300 cache write");
    expect(dialog).toHaveTextContent("Cache write (5m)");
    expect(dialog).toHaveTextContent("Cache write (1h)");
    expect(dialog).toHaveTextContent("enabled (8192 tokens)");
    expect(dialog).toHaveTextContent("Unknown (unpriced or historical)");
  });
});

describe("RecentRequestsTable", () => {
  beforeEach(() => {
    toastSuccess.mockReset();
    toastError.mockReset();
    useAuthStore.setState({
      role: "admin",
      permissions: ADMIN_PERMISSIONS,
      canWrite: true,
    });
  });

  afterEach(() => {
    if (originalClipboard) {
      Object.defineProperty(navigator, "clipboard", originalClipboard);
    }

    if (originalIsSecureContext) {
      Object.defineProperty(window, "isSecureContext", originalIsSecureContext);
    }
  });

  it("renders every existing column when layout props are omitted", () => {
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[LAYOUT_REQUEST]}
      />,
    );

    expect(screen.getAllByRole("columnheader")).toHaveLength(ALL_REQUEST_LOG_COLUMNS.length);
    expect(screen.getByText("Layout Key")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "View Details" })).toBeInTheDocument();
  });

  it("renders only selected headers and matching row cells", () => {
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[LAYOUT_REQUEST]}
        visibleColumns={["time", "model"]}
      />,
    );

    expect(screen.getAllByRole("columnheader")).toHaveLength(2);
    expect(screen.getByRole("columnheader", { name: "Time" })).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "Model" })).toBeInTheDocument();
    expect(screen.queryByRole("columnheader", { name: "API Key" })).not.toBeInTheDocument();
    expect(screen.queryByText("Layout Key")).not.toBeInTheDocument();
    expect(screen.getByText("GPT 5.1")).toBeInTheDocument();
  });

  it("resizes only the selected column by pointer and clamps it to bounds", () => {
    const onColumnWidthChange = vi.fn();
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[LAYOUT_REQUEST]}
        visibleColumns={["time", "account"]}
        columnWidths={{ time: 112, account: 160 }}
        onColumnWidthChange={onColumnWidthChange}
      />,
    );

    const accountSeparator = screen.getByRole("separator", {
      name: "Resize Account column",
    });
    fireEvent.pointerDown(accountSeparator, { pointerId: 7, clientX: 100 });
    fireEvent.pointerMove(accountSeparator, { pointerId: 7, clientX: 164 });
    fireEvent.pointerUp(accountSeparator, { pointerId: 7, clientX: 164 });

    expect(onColumnWidthChange).toHaveBeenCalledWith("account", 224);
    expect(onColumnWidthChange).not.toHaveBeenCalledWith("time", expect.any(Number));

    onColumnWidthChange.mockClear();
    fireEvent.pointerDown(accountSeparator, { pointerId: 8, clientX: 100 });
    fireEvent.pointerMove(accountSeparator, { pointerId: 8, clientX: 10_000 });
    expect(onColumnWidthChange).toHaveBeenLastCalledWith(
      "account",
      MAX_REQUEST_LOG_COLUMN_WIDTH,
    );
  });

  it("resizes with arrow keys within bounds and sums visible widths", () => {
    const onColumnWidthChange = vi.fn();
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[LAYOUT_REQUEST]}
        visibleColumns={["time", "account"]}
        columnWidths={{ time: MIN_REQUEST_LOG_COLUMN_WIDTH, account: 200 }}
        onColumnWidthChange={onColumnWidthChange}
      />,
    );

    expect(screen.getByRole("table")).toHaveStyle({
      width: `${MIN_REQUEST_LOG_COLUMN_WIDTH + 200}px`,
      minWidth: `${MIN_REQUEST_LOG_COLUMN_WIDTH + 200}px`,
    });

    const timeSeparator = screen.getByRole("separator", {
      name: "Resize Time column",
    });
    fireEvent.keyDown(timeSeparator, { key: "ArrowLeft" });
    expect(onColumnWidthChange).toHaveBeenLastCalledWith(
      "time",
      MIN_REQUEST_LOG_COLUMN_WIDTH,
    );

    const accountSeparator = screen.getByRole("separator", {
      name: "Resize Account column",
    });
    fireEvent.keyDown(accountSeparator, { key: "ArrowRight" });
    expect(onColumnWidthChange).toHaveBeenLastCalledWith(
      "account",
      200 + REQUEST_LOG_COLUMN_WIDTH_STEP,
    );
  });

  it("pins the table to the configured width sum so surplus space is not redistributed", () => {
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[LAYOUT_REQUEST]}
        visibleColumns={["time", "account"]}
        columnWidths={{ time: 112, account: 160 }}
        onColumnWidthChange={vi.fn()}
      />,
    );

    // An explicit width (not merely a minimum) keeps configured column widths
    // independent when their sum is smaller than the container.
    expect(screen.getByRole("table")).toHaveStyle({
      width: "272px",
      minWidth: "272px",
    });
  });

  it("renders rows with status badges and supports request details and copy actions", async () => {
    const longError = "Rate limit reached while processing this request ".repeat(3);
    const writeText = vi.fn().mockResolvedValue(undefined);

    Object.defineProperty(window, "isSecureContext", {
      configurable: true,
      value: true,
    });
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });

    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
         accounts={[
           {
             accountId: "acc-primary",
             email: "primary@example.com",
             displayName: "Primary Account",
             planType: "plus",
             status: "active",
             limitWarmupEnabled: false,
             creditPolicy: "spend",
             additionalQuotas: [],
             turboUltrafast: true,
             turboAutoOff: true,
             turboModels: [],
             fiveHourWindowIdle: false,
           },
         ]}
        requests={[
          {
            id: 2,
            requestedAt: ISO,
            accountId: "acc-primary",
            planType: "plus",
            apiKeyName: "Key Alpha",
            apiKeyId: "key-alpha",
            requestId: "req-1",
            conversationId: null,
            archiveRequestId: "archive-req-1",
            requestKind: "normal",
            model: "gpt-5.1",
            requestedModel: null,
            source: null,
            serviceTier: "default",
            requestedServiceTier: "priority",
            actualServiceTier: "default",
            transport: "websocket",
             status: "rate_limit",
             errorCode: "rate_limit_exceeded",
             errorMessage: longError,
            ...NULL_FAILURE_METADATA,
            failurePhase: "upstream",
            failureDetail: "owner_account_unavailable",
            upstreamStatusCode: 429,
            upstreamErrorCode: "usage_limit_reached",
            ...NULL_USERAGENT_METADATA,
            upstreamTransport: "auto",
            upstreamProxyRouteMode: "account_bound",
            upstreamProxyPoolId: "pool-1",
            upstreamProxyEndpointId: "endpoint-1",
            upstreamProxyFallbackUsed: true,
            upstreamProxyFailClosedReason: "no_healthy_endpoint",
             tokens: 1200,
             inputTokens: 1000,
             outputTokens: 200,
             outputTokensRaw: null,
             latencyFirstTokenMs: null,
            latencyQueueMs: null,
             cachedInputTokens: 200,
             reasoningEffort: "high",
             costUsd: 0.01,
             costBreakdown: {
               inputUsd: 0.004,
               cachedInputUsd: 0.001,
               outputUsd: 0.005,
               totalUsd: 0.01,
             },
             latencyMs: 1000,
           },
         ]}
       />,
    );

    expect(screen.getByText("Primary Account")).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "Plus" })).toBeInTheDocument();
    expect(screen.getByText("Key Alpha")).toBeInTheDocument();
    const modelLabel = screen.getByTitle("gpt-5.1");
    expect(modelLabel).toHaveTextContent("GPT 5.1 high");
    expect(modelLabel.textContent).not.toContain("default");
    expect(within(modelLabel).getByText("high")).toHaveClass("text-muted-foreground");
    expect(screen.getByText(/Fast requested · billed Default$/)).toBeInTheDocument();
    expect(screen.getByText("WS")).toBeInTheDocument();
    expect(screen.getByText("Up Auto")).toBeInTheDocument();
    expect(screen.getByText("Rate limit")).toBeInTheDocument();
    expect(screen.getByText("rate_limit_exceeded")).toBeInTheDocument();

    const dialog = openRequestDetails();
    expect(dialog).toBeInTheDocument();
    expect(within(dialog).getByText("Request Details")).toBeInTheDocument();
    expect(within(dialog).getByText("req-1")).toBeInTheDocument();
    expect(within(dialog).getByTestId("request-archive-panel")).toHaveTextContent("Archive for archive-req-1");
    expect(within(dialog).getByText("rate_limit_exceeded")).toBeInTheDocument();
    expect(within(dialog).getByText("Upstream error code")).toBeInTheDocument();
    expect(within(dialog).getByText("usage_limit_reached")).toBeInTheDocument();
    expect(within(dialog).getByText("Upstream status")).toBeInTheDocument();
    expect(within(dialog).getByText("429")).toBeInTheDocument();
    expect(within(dialog).getByText("Failure stage")).toBeInTheDocument();
    expect(within(dialog).getByText("upstream: owner_account_unavailable")).toBeInTheDocument();
    expect(dialog.textContent).toContain("Rate limit reached while processing this request");
    expect(within(dialog).getByText("1.0 s")).toBeInTheDocument();
    expect(within(dialog).getByText("Route mode")).toBeInTheDocument();
    expect(within(dialog).getByText("account_bound")).toBeInTheDocument();
    expect(within(dialog).getByText("Proxy pool")).toBeInTheDocument();
    expect(within(dialog).getByText("pool-1")).toBeInTheDocument();
    expect(within(dialog).getByText("Proxy endpoint")).toBeInTheDocument();
    expect(within(dialog).getByText("endpoint-1")).toBeInTheDocument();
    expect(within(dialog).getByText("Same-pool fallback")).toBeInTheDocument();
    expect(within(dialog).getByText("Used")).toBeInTheDocument();
    expect(within(dialog).getByText("Fail-closed reason")).toBeInTheDocument();
    expect(within(dialog).getByText("no_healthy_endpoint")).toBeInTheDocument();

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Copy Request ID" }));
      await Promise.resolve();
    });

    expect(writeText).toHaveBeenCalledWith("req-1");
    expect(toastSuccess).toHaveBeenCalledWith("Copied to clipboard");
    expect(screen.getByRole("button", { name: "Copy Request ID Copied" })).toBeInTheDocument();

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Copy Error" }));
      await Promise.resolve();
    });

    expect(writeText).toHaveBeenCalledWith(longError);
  });

  it.each([
    { status: "cancelled", errorCode: "client_disconnected", label: "Cancelled", badgeClass: "bg-sky-500/15" },
    { status: "interrupted", errorCode: "interrupted", label: "Interrupted", badgeClass: "bg-indigo-500/10" },
  ])("renders $status requests with a distinct non-error badge", ({ status, errorCode, label, badgeClass }) => {
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[
          {
            id: 3,
            requestedAt: ISO,
            accountId: "acc-cancelled",
            planType: "plus",
            apiKeyName: "Key Cancelled",
            apiKeyId: "key-cancelled",
            requestId: "req-cancelled",
            conversationId: null,
            requestKind: "normal",
            model: "gpt-5.1",
            requestedModel: null,
            source: null,
            serviceTier: null,
            requestedServiceTier: null,
            actualServiceTier: null,
            transport: "http",
            ...NULL_USERAGENT_METADATA,
            status,
            errorCode,
            errorMessage: null,
            ...NULL_FAILURE_METADATA,
            tokens: 1,
            inputTokens: 1,
            outputTokens: 0,
            outputTokensRaw: 0,
            reasoningTokens: null,
            cachedInputTokens: 0,
            reasoningEffort: null,
            costUsd: 0,
            costBreakdown: null,
            latencyMs: 10,
            latencyFirstTokenMs: null,
            latencyQueueMs: null,
          },
        ]}
      />,
    );

    const badge = screen.getByText(label);

    expect(badge).toHaveClass(badgeClass);
    expect(badge).not.toHaveClass("bg-zinc-500/15");
  });

  it("shows TTFT and output-token TPS beside tokens", () => {
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[
          {
            id: 4,
            requestedAt: ISO,
            accountId: "acc-speed",
            planType: "plus",
            apiKeyName: "Key Speed",
            apiKeyId: "key-speed",
            requestId: "req-speed",
            conversationId: null,
            requestKind: "normal",
            model: "gpt-5.1",
            requestedModel: null,
            source: null,
            serviceTier: null,
            requestedServiceTier: null,
            actualServiceTier: null,
            transport: "http",
            ...NULL_USERAGENT_METADATA,
            status: "ok",
            errorCode: null,
            errorMessage: null,
            ...NULL_FAILURE_METADATA,
            tokens: 1200,
            inputTokens: 1000,
            outputTokens: 200,
            outputTokensRaw: 200,
            reasoningTokens: 40,
            cachedInputTokens: 0,
            reasoningEffort: null,
            costUsd: 0,
            costBreakdown: null,
            latencyMs: 1000,
            latencyFirstTokenMs: 200,
            latencyQueueMs: null,
          },
        ]}
      />,
    );

    const row = screen.getByText("GPT 5.1").closest("tr");

    expect(row).not.toBeNull();
    expect(within(row as HTMLElement).getByText("200ms")).toBeInTheDocument();
    expect(within(row as HTMLElement).getByText("200.0")).toBeInTheDocument();
  });

  it("shows reasoning as secondary token metadata and an included-output detail", () => {
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[
          {
            ...LAYOUT_REQUEST,
            requestId: "req-reasoning",
            reasoningTokens: 80,
          },
        ]}
      />,
    );

    expect(screen.getByText("1.2K")).toBeInTheDocument();
    expect(screen.getByText("80 reasoning")).toBeInTheDocument();

    const dialog = openRequestDetails();
    const reasoningLabel = within(dialog).getByText(
      "Reasoning tokens (included in output)",
    );
    expect(reasoningLabel.parentElement?.parentElement).toHaveTextContent("80");
  });

  it("renders a known zero reasoning count", () => {
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[
          {
            ...LAYOUT_REQUEST,
            requestId: "req-zero-reasoning",
            reasoningTokens: 0,
          },
        ]}
      />,
    );

    expect(screen.getByText("0 reasoning")).toBeInTheDocument();
    const dialog = openRequestDetails();
    const reasoningLabel = within(dialog).getByText(
      "Reasoning tokens (included in output)",
    );
    expect(reasoningLabel.parentElement?.parentElement).toHaveTextContent("0");
  });

  it("omits unknown reasoning usage instead of estimating it", () => {
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[
          {
            ...LAYOUT_REQUEST,
            requestId: "req-unknown-reasoning",
            reasoningTokens: null,
          },
        ]}
      />,
    );

    expect(screen.queryByText(/reasoning/i)).not.toBeInTheDocument();
    const dialog = openRequestDetails();
    expect(
      within(dialog).queryByText("Reasoning tokens (included in output)"),
    ).not.toBeInTheDocument();
  });

  it("does not calculate TPS from fallback output tokens", () => {
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[
          {
            id: 5,
            requestedAt: ISO,
            accountId: "acc-reasoning",
            planType: "plus",
            apiKeyName: "Key Reasoning",
            apiKeyId: "key-reasoning",
            requestId: "req-reasoning",
            conversationId: null,
            requestKind: "normal",
            model: "gpt-5.1",
            requestedModel: null,
            source: null,
            serviceTier: null,
            requestedServiceTier: null,
            actualServiceTier: null,
            transport: "http",
            ...NULL_USERAGENT_METADATA,
            status: "ok",
            errorCode: null,
            errorMessage: null,
            ...NULL_FAILURE_METADATA,
            tokens: 1200,
            inputTokens: 1000,
            outputTokens: 200,
            outputTokensRaw: null,
            cachedInputTokens: 0,
            reasoningEffort: null,
            costUsd: 0,
            costBreakdown: null,
            latencyMs: 1000,
            latencyFirstTokenMs: 200,
            latencyQueueMs: null,
          },
        ]}
      />,
    );

    const row = screen.getByText("GPT 5.1").closest("tr");

    expect(row).not.toBeNull();
    expect(within(row as HTMLElement).getByText("200ms")).toBeInTheDocument();
    expect(within(row as HTMLElement).getByText("--")).toBeInTheDocument();
    expect(within(row as HTMLElement).queryByText("250.0")).not.toBeInTheDocument();
  });

  it("renders first-run empty copy when no filters are applied", () => {
    render(<RecentRequestsTable {...PAGINATION_PROPS} total={0} accounts={[]} requests={[]} />);
    expect(screen.getByText("No requests yet")).toBeInTheDocument();
    expect(
      screen.getByText("Requests will appear here after clients start using the proxy."),
    ).toBeInTheDocument();
    expect(screen.queryByText("No request logs match the current filters.")).not.toBeInTheDocument();
  });

  it("renders filter-empty copy when a later page has no rows but logs exist", () => {
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        total={40}
        offset={25}
        accounts={[]}
        requests={[]}
      />,
    );
    expect(screen.getByText("No matching requests")).toBeInTheDocument();
    expect(screen.getByText("No request logs match the current filters.")).toBeInTheDocument();
    expect(screen.queryByText("No requests yet")).not.toBeInTheDocument();
  });

  it("renders filter-empty copy when filters are applied", () => {
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        total={0}
        accounts={[]}
        requests={[]}
        filtersApplied
      />,
    );
    expect(screen.getByText("No matching requests")).toBeInTheDocument();
    expect(screen.getByText("No request logs match the current filters.")).toBeInTheDocument();
  });

  it.each([
    ["guests", { role: "guest" as const, permissions: ["read"], canWrite: false }],
    ["operators without conversations:read", { role: "admin" as const, permissions: OPERATOR_PERMISSIONS, canWrite: true }],
  ])("hides identifying metadata and archive controls from %s", (_label, auth) => {
    useAuthStore.setState(auth);

    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[
          {
            id: 6,
            requestedAt: ISO,
            accountId: null,
            planType: null,
            apiKeyName: null,
            apiKeyId: null,
            requestId: "req-guest",
            archiveRequestId: null,
            conversationId: null,
            requestKind: "normal",
            model: "gpt-5.1",
            requestedModel: null,
            source: null,
            serviceTier: null,
            requestedServiceTier: null,
            actualServiceTier: null,
            transport: "http",
            useragent: null,
            useragentGroup: "codex-cli",
            clientIp: null,
            status: "ok",
            errorCode: null,
            errorMessage: null,
            ...NULL_FAILURE_METADATA,
            tokens: 120,
            inputTokens: 100,
            outputTokens: 20,
            outputTokensRaw: 20,
            latencyFirstTokenMs: 50,
            latencyQueueMs: null,
            cachedInputTokens: 0,
            reasoningEffort: null,
            costUsd: 0.01,
            costBreakdown: null,
            latencyMs: 250,
          },
        ]}
      />,
    );

    const dialog = openRequestDetails();

    expect(within(dialog).getByText("req-guest")).toBeInTheDocument();
    expect(within(dialog).getByText("gpt-5.1")).toBeInTheDocument();
    expect(within(dialog).queryByText("User Agent")).not.toBeInTheDocument();
    expect(within(dialog).queryByText("Client IP")).not.toBeInTheDocument();
    expect(within(dialog).queryByText("Conversation ID")).not.toBeInTheDocument();
    expect(within(dialog).queryByTestId("request-archive-panel")).not.toBeInTheDocument();
  });

  it("shows warmup marker only for warmup rows", () => {
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        total={2}
        hasMore
        accounts={[]}
        requests={[
          {
            id: 7,
            requestedAt: ISO,
            accountId: "acc-normal",
            planType: null,
            apiKeyName: null,
            apiKeyId: null,
            requestId: "req-normal",
            conversationId: null,
            requestKind: "normal",
            source: null,
            ...NULL_FAILURE_METADATA,
            model: "gpt-5.1",
            requestedModel: null,
            serviceTier: null,
            requestedServiceTier: null,
            actualServiceTier: null,
            transport: "http",
            ...NULL_USERAGENT_METADATA,
            status: "ok",
            errorCode: null,
            errorMessage: null,
            tokens: 1,
            inputTokens: 1,
            outputTokens: 0,
            outputTokensRaw: null,
            latencyFirstTokenMs: null,
            latencyQueueMs: null,
            cachedInputTokens: null,
            reasoningEffort: null,
            costUsd: 0,
            costBreakdown: null,
            latencyMs: 1,
          },
          {
            id: 8,
            requestedAt: ISO,
            accountId: "acc-warmup",
            planType: null,
            apiKeyName: null,
            apiKeyId: null,
            requestId: "req-warmup",
            conversationId: null,
            requestKind: "warmup",
            source: null,
            ...NULL_FAILURE_METADATA,
            model: "gpt-5.1",
            requestedModel: null,
            serviceTier: null,
            requestedServiceTier: null,
            actualServiceTier: null,
            transport: "http",
            ...NULL_USERAGENT_METADATA,
             status: "ok",
             errorCode: null,
             errorMessage: null,
            tokens: 1,
            inputTokens: 1,
            outputTokens: 0,
            outputTokensRaw: null,
            latencyFirstTokenMs: null,
            latencyQueueMs: null,
            cachedInputTokens: null,
            reasoningEffort: null,
            costUsd: 0,
            costBreakdown: null,
            latencyMs: 1,
          },
        ]}
      />,
    );

    expect(screen.getByText("Unknown · Warmup")).toBeInTheDocument();
    expect(screen.queryByText("Normal")).not.toBeInTheDocument();
  });

  it("renders placeholder transport for legacy rows", () => {
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[
          {
            id: 9,
            requestedAt: ISO,
            accountId: "acc-legacy",
            planType: null,
            apiKeyName: null,
            apiKeyId: null,
            requestId: "req-legacy",
            conversationId: null,
            requestKind: "normal",
            model: "gpt-5.1",
            requestedModel: null,
            source: null,
            serviceTier: null,
            requestedServiceTier: null,
            actualServiceTier: null,
            transport: null,
            ...NULL_USERAGENT_METADATA,
             status: "ok",
             errorCode: null,
             errorMessage: null,
            ...NULL_FAILURE_METADATA,
             tokens: 1,
             inputTokens: 1,
             outputTokens: 0,
             outputTokensRaw: null,
             latencyFirstTokenMs: null,
            latencyQueueMs: null,
             cachedInputTokens: null,
             reasoningEffort: null,
             costUsd: 0,
             costBreakdown: null,
             latencyMs: 1,
           },
         ]}
       />,
    );

    const row = screen.getByText("GPT 5.1").closest("tr");
    expect(row).not.toBeNull();
    expect(within(row as HTMLElement).getAllByText("--").length).toBeGreaterThan(0);
  });

  it("shows details action for error-code-only rows", async () => {
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[
          {
            id: 10,
            requestedAt: ISO,
            accountId: "acc-legacy",
            planType: null,
            apiKeyName: null,
            apiKeyId: null,
            requestId: "req-error-code",
            conversationId: null,
            requestKind: "normal",
            model: "gpt-5.1",
            requestedModel: null,
            source: null,
            serviceTier: null,
            requestedServiceTier: null,
            actualServiceTier: null,
            transport: "http",
            ...NULL_USERAGENT_METADATA,
             status: "error",
             errorCode: "upstream_error",
             errorMessage: null,
            ...NULL_FAILURE_METADATA,
             tokens: 1,
             inputTokens: 1,
             outputTokens: 0,
             outputTokensRaw: null,
             latencyFirstTokenMs: null,
            latencyQueueMs: null,
             cachedInputTokens: null,
             reasoningEffort: null,
             costUsd: 0,
             costBreakdown: null,
             latencyMs: 1,
           },
         ]}
       />,
    );

    const dialog = openRequestDetails();

    expect(dialog).toHaveTextContent("upstream_error");
    expect(dialog).toHaveTextContent("Full Error");
  });

  it("shows a cost section for ok rows", () => {
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[
          {
            id: 11,
            requestedAt: ISO,
            accountId: "acc-cost",
            planType: "plus",
            apiKeyName: "Key Cost",
            apiKeyId: "key-cost",
            requestId: "req-cost",
            conversationId: null,
            requestKind: "normal",
            model: "gpt-5.1",
            requestedModel: null,
            source: null,
            serviceTier: null,
            requestedServiceTier: null,
            actualServiceTier: null,
            transport: "http",
            ...NULL_USERAGENT_METADATA,
            status: "ok",
            errorCode: null,
            errorMessage: null,
            ...NULL_FAILURE_METADATA,
            tokens: 1400,
            inputTokens: 1000,
            outputTokens: 400,
            outputTokensRaw: null,
            latencyFirstTokenMs: null,
            latencyQueueMs: null,
            cachedInputTokens: 200,
            reasoningEffort: null,
            costUsd: 0.01,
            costBreakdown: {
              inputUsd: 0.004,
              cachedInputUsd: 0.002,
              outputUsd: 0.004,
              totalUsd: 0.01,
            },
            latencyMs: 100,
          },
        ]}
      />,
    );

    const dialog = openRequestDetails();
    const costSection = within(dialog).getByText("Cost").closest("div.space-y-2");

    expect(within(dialog).getByText("Cost")).toBeInTheDocument();
    expect(costSection).toHaveTextContent("$0.01 =");
    expect(costSection).toHaveTextContent("800 Input ($0.00)");
    expect(costSection).toHaveTextContent("200 Cached ($0.00)");
    expect(costSection).toHaveTextContent("400 Output ($0.00)");
  });

  it("shows the full user agent in request details when present", () => {
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[
          {
            id: 12,
            requestedAt: ISO,
            accountId: "acc-useragent",
            planType: "plus",
            apiKeyName: "Key Agent",
            apiKeyId: "key-agent",
            requestId: "req-useragent",
            conversationId: null,
            requestKind: "normal",
            model: "gpt-5.1",
            requestedModel: null,
            source: null,
            serviceTier: null,
            requestedServiceTier: null,
            actualServiceTier: null,
            transport: "http",
            useragent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36",
            useragentGroup: "Mozilla",
            clientIp: "203.0.113.7",
            status: "ok",
            errorCode: null,
            errorMessage: null,
            ...NULL_FAILURE_METADATA,
            tokens: 1,
            inputTokens: 1,
            outputTokens: 0,
            outputTokensRaw: null,
            latencyFirstTokenMs: null,
            latencyQueueMs: null,
            cachedInputTokens: null,
            reasoningEffort: null,
            costUsd: 0,
            costBreakdown: null,
            latencyMs: 1,
          },
        ]}
      />,
    );

    const dialog = openRequestDetails();
    const dialogText = dialog.textContent ?? "";
    const errorCodeIndex = dialogText.indexOf("Error Code");
    const userAgentIndex = dialogText.indexOf("User Agent");
    const clientIpIndex = dialogText.indexOf("Client IP");

    expect(within(dialog).getByText("User Agent")).toBeInTheDocument();
    expect(
      within(dialog).getByText("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36"),
    ).toBeInTheDocument();
    expect(within(dialog).getByText("Client IP")).toBeInTheDocument();
    expect(within(dialog).getByText("203.0.113.7")).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Copy User Agent" })).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Copy Client IP" })).toBeInTheDocument();
    expect(errorCodeIndex).toBeGreaterThanOrEqual(0);
    expect(userAgentIndex).toBeGreaterThan(errorCodeIndex);
    expect(clientIpIndex).toBeGreaterThan(userAgentIndex);
  });

  it("shows an em dash for missing user agent in request details", () => {
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[
          {
            id: 13,
            requestedAt: ISO,
            accountId: "acc-no-useragent",
            planType: null,
            apiKeyName: null,
            apiKeyId: null,
            requestId: "req-no-useragent",
            conversationId: null,
            requestKind: "normal",
            model: "gpt-5.1",
            requestedModel: null,
            source: null,
            serviceTier: null,
            requestedServiceTier: null,
            actualServiceTier: null,
            transport: "http",
            useragent: null,
            useragentGroup: null,
            clientIp: null,
            status: "ok",
            errorCode: null,
            errorMessage: null,
            ...NULL_FAILURE_METADATA,
            tokens: 1,
            inputTokens: 1,
            outputTokens: 0,
            outputTokensRaw: null,
            latencyFirstTokenMs: null,
            latencyQueueMs: null,
            cachedInputTokens: null,
            reasoningEffort: null,
            costUsd: 0,
            costBreakdown: null,
            latencyMs: 1,
          },
        ]}
      />,
    );

    const dialog = openRequestDetails();
    const userAgentField = within(dialog).getByText("User Agent").closest("div.space-y-1");
    const clientIpField = within(dialog).getByText("Client IP").closest("div.space-y-1");

    expect(userAgentField).not.toBeNull();
    expect(userAgentField).toHaveTextContent("User Agent");
    expect(userAgentField).toHaveTextContent("—");
    expect(clientIpField).not.toBeNull();
    expect(clientIpField).toHaveTextContent("Client IP");
    expect(clientIpField).toHaveTextContent("—");
    expect(within(dialog).queryByRole("button", { name: "Copy" })).not.toBeInTheDocument();
  });

  it("hides the cost section for non-ok rows", () => {
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[
          {
            id: 14,
            requestedAt: ISO,
            accountId: "acc-no-cost",
            planType: null,
            apiKeyName: null,
            apiKeyId: null,
            requestId: "req-no-cost",
            conversationId: null,
            requestKind: "normal",
            model: "gpt-5.1",
            requestedModel: null,
            source: null,
            serviceTier: null,
            requestedServiceTier: null,
            actualServiceTier: null,
            transport: "http",
            ...NULL_USERAGENT_METADATA,
            status: "error",
            errorCode: "upstream_error",
            errorMessage: "boom",
            ...NULL_FAILURE_METADATA,
            tokens: 1,
            inputTokens: 1,
            outputTokens: 0,
            outputTokensRaw: null,
            latencyFirstTokenMs: null,
            latencyQueueMs: null,
            cachedInputTokens: 0,
            reasoningEffort: null,
            costUsd: 0.01,
            costBreakdown: {
              inputUsd: 0.01,
              cachedInputUsd: null,
              outputUsd: null,
              totalUsd: 0.01,
            },
            latencyMs: 1,
          },
        ]}
      />,
    );

    const dialog = openRequestDetails();

    expect(within(dialog).queryByText("Cost")).not.toBeInTheDocument();
  });

  it("renders only available cost segments for partial data", () => {
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[
          {
            id: 15,
            requestedAt: ISO,
            accountId: "acc-partial-cost",
            planType: "plus",
            apiKeyName: "Key Partial",
            apiKeyId: "key-partial",
            requestId: "req-partial-cost",
            conversationId: null,
            requestKind: "normal",
            model: "gpt-5.1",
            requestedModel: null,
            source: null,
            serviceTier: null,
            requestedServiceTier: null,
            actualServiceTier: null,
            transport: "http",
            ...NULL_USERAGENT_METADATA,
            status: "ok",
            errorCode: null,
            errorMessage: null,
            ...NULL_FAILURE_METADATA,
            tokens: 700,
            inputTokens: 700,
            outputTokens: null,
            outputTokensRaw: null,
            latencyFirstTokenMs: null,
            latencyQueueMs: null,
            cachedInputTokens: 200,
            reasoningEffort: null,
            costUsd: 0.01,
            costBreakdown: {
              inputUsd: 0.006,
              cachedInputUsd: 0.004,
              outputUsd: null,
              totalUsd: 0.01,
            },
            latencyMs: 1,
          },
        ]}
      />,
    );

    const dialog = openRequestDetails();
    const costSection = within(dialog).getByText("Cost").closest("div.space-y-2");

    expect(within(dialog).getByText("Cost")).toBeInTheDocument();
    expect(costSection).toHaveTextContent("$0.01 =");
    expect(costSection).toHaveTextContent("500 Input ($0.01)");
    expect(costSection).toHaveTextContent("200 Cached ($0.00)");
    expect(costSection).not.toHaveTextContent("Output");
  });

  it("renders available cost segments when total cost is unavailable", () => {
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[
          {
            id: 16,
            requestedAt: ISO,
            accountId: "acc-partial-no-total",
            planType: "plus",
            apiKeyName: "Key Partial No Total",
            apiKeyId: "key-partial-no-total",
            requestId: "req-partial-no-total",
            conversationId: null,
            requestKind: "normal",
            model: "gpt-5.1",
            requestedModel: null,
            source: null,
            serviceTier: null,
            requestedServiceTier: null,
            actualServiceTier: null,
            transport: "http",
            ...NULL_USERAGENT_METADATA,
            status: "ok",
            errorCode: null,
            errorMessage: null,
            ...NULL_FAILURE_METADATA,
            tokens: null,
            inputTokens: 1000,
            outputTokens: null,
            outputTokensRaw: null,
            latencyFirstTokenMs: null,
            latencyQueueMs: null,
            cachedInputTokens: 200,
            reasoningEffort: null,
            costUsd: null,
            costBreakdown: {
              inputUsd: 0.006,
              cachedInputUsd: 0.004,
              outputUsd: null,
              totalUsd: null,
            },
            latencyMs: 1,
          },
        ]}
      />,
    );

    const dialog = openRequestDetails();
    const costSection = within(dialog).getByText("Cost").closest("div.space-y-2");

    expect(within(dialog).getByText("Cost")).toBeInTheDocument();
    expect(costSection).not.toHaveTextContent("=");
    expect(costSection).toHaveTextContent("800 Input ($0.01)");
    expect(costSection).toHaveTextContent("200 Cached ($0.00)");
    expect(costSection).not.toHaveTextContent("Output");
  });

  it("shows the full user agent in request details when present", () => {
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[
          {
            id: 17,
            requestedAt: ISO,
            accountId: "acc-useragent",
            planType: "plus",
            apiKeyName: "Key Agent",
            apiKeyId: "key-agent",
            requestId: "req-useragent",
            conversationId: null,
            requestKind: "normal",
            model: "gpt-5.1",
            requestedModel: null,
            source: null,
            serviceTier: null,
            requestedServiceTier: null,
            actualServiceTier: null,
            transport: "http",
            useragent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36",
            useragentGroup: "Mozilla",
            clientIp: "203.0.113.7",
            status: "ok",
            errorCode: null,
            errorMessage: null,
            ...NULL_FAILURE_METADATA,
            tokens: 1,
            inputTokens: 1,
            outputTokens: 0,
            outputTokensRaw: null,
            latencyFirstTokenMs: null,
            latencyQueueMs: null,
            cachedInputTokens: null,
            reasoningEffort: null,
            costUsd: 0,
            costBreakdown: null,
            latencyMs: 1,
          },
        ]}
      />,
    );

    const dialog = openRequestDetails();
    const dialogText = dialog.textContent ?? "";
    const errorCodeIndex = dialogText.indexOf("Error Code");
    const userAgentIndex = dialogText.indexOf("User Agent");
    const clientIpIndex = dialogText.indexOf("Client IP");

    expect(within(dialog).getByText("User Agent")).toBeInTheDocument();
    expect(
      within(dialog).getByText("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36"),
    ).toBeInTheDocument();
    expect(within(dialog).getByText("Client IP")).toBeInTheDocument();
    expect(within(dialog).getByText("203.0.113.7")).toBeInTheDocument();
    expect(errorCodeIndex).toBeGreaterThanOrEqual(0);
    expect(userAgentIndex).toBeGreaterThan(errorCodeIndex);
    expect(clientIpIndex).toBeGreaterThan(userAgentIndex);
  });

  it("shows an em dash for missing user agent in request details", () => {
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[
          {
            id: 18,
            requestedAt: ISO,
            accountId: "acc-no-useragent",
            planType: null,
            apiKeyName: null,
            apiKeyId: null,
            requestId: "req-no-useragent",
            conversationId: null,
            requestKind: "normal",
            model: "gpt-5.1",
            requestedModel: null,
            source: null,
            serviceTier: null,
            requestedServiceTier: null,
            actualServiceTier: null,
            transport: "http",
            useragent: null,
            useragentGroup: null,
            clientIp: null,
            status: "ok",
            errorCode: null,
            errorMessage: null,
            ...NULL_FAILURE_METADATA,
            tokens: 1,
            inputTokens: 1,
            outputTokens: 0,
            outputTokensRaw: null,
            latencyFirstTokenMs: null,
            latencyQueueMs: null,
            cachedInputTokens: null,
            reasoningEffort: null,
            costUsd: 0,
            costBreakdown: null,
            latencyMs: 1,
          },
        ]}
      />,
    );

    const dialog = openRequestDetails();
    const userAgentField = within(dialog).getByText("User Agent").closest("div.space-y-1");
    const clientIpField = within(dialog).getByText("Client IP").closest("div.space-y-1");

    expect(userAgentField).not.toBeNull();
    expect(userAgentField).toHaveTextContent("User Agent");
    expect(userAgentField).toHaveTextContent("—");
    expect(clientIpField).not.toBeNull();
    expect(clientIpField).toHaveTextContent("Client IP");
    expect(clientIpField).toHaveTextContent("—");
    expect(within(dialog).getByText("1 ms")).toBeInTheDocument();
  });

  it("shows token counts even when component prices are unavailable", () => {
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[
          {
            id: 19,
            requestedAt: ISO,
            accountId: "acc-total-only-cost",
            planType: "plus",
            apiKeyName: "Key Total Only",
            apiKeyId: "key-total-only",
            requestId: "req-total-only-cost",
            conversationId: null,
            requestKind: "normal",
            model: "gpt-5.1",
            requestedModel: null,
            source: null,
            serviceTier: null,
            requestedServiceTier: null,
            actualServiceTier: null,
            transport: "http",
            useragent: null,
            useragentGroup: null,
            clientIp: null,
            status: "ok",
            errorCode: null,
            errorMessage: null,
            ...NULL_FAILURE_METADATA,
            tokens: 1500,
            inputTokens: 1000,
            outputTokens: 500,
            outputTokensRaw: null,
            latencyFirstTokenMs: null,
            latencyQueueMs: null,
            cachedInputTokens: null,
            reasoningEffort: null,
            costUsd: 4.321234,
            costBreakdown: {
              inputUsd: null,
              cachedInputUsd: null,
              outputUsd: null,
              totalUsd: 4.321234,
            },
            latencyMs: 1,
          },
        ]}
      />,
    );

    const dialog = openRequestDetails();

    const costSection = within(dialog).getByText("Cost").closest("div.space-y-2");
    expect(costSection).toHaveTextContent("1K Input");
    expect(costSection).toHaveTextContent("500 Output");
  });

  it("opens conversation details lazily without changing filters and can select another conversation", async () => {
    const ids = ["conv / encoded?#", "conv-next"];
    const fetchedIds: string[] = [];
    const onConversationClick = vi.fn();
    const onOffsetChange = vi.fn();
    const onLimitChange = vi.fn();
    const originalLocation = window.location.href;
    server.use(http.get("/api/conversations/:id", ({ params }) => {
      const id = String(params.id);
      fetchedIds.push(id);
      return HttpResponse.json(createConversationDetails({ conversationId: id }));
    }));
    renderWithProviders(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        offset={25}
        total={27}
        accounts={[]}
        requests={ids.map((conversationId) => createRequestLogEntry({ requestId: `req-${conversationId}`, conversationId }))}
        onConversationClick={onConversationClick}
        onOffsetChange={onOffsetChange}
        onLimitChange={onLimitChange}
      />,
    );

    for (const [index, id] of ids.entries()) {
      fireEvent.click(screen.getAllByRole("button", { name: "View Details" })[index]);
      const requestDialog = screen.getByRole("dialog");
      expect(fetchedIds).toHaveLength(index);
      fireEvent.click(within(requestDialog).getByRole("button", { name: `View details for conversation ${id}` }));
      expect(await screen.findByText(id)).toBeInTheDocument();
      const detailsDialog = screen.getByRole("dialog");
      expect(within(detailsDialog).getByText(id)).toBeInTheDocument();
      expect(within(detailsDialog).getByRole("heading", { name: "Conversation Details" })).toBeInTheDocument();
      expect(screen.queryByRole("heading", { name: "Request Details" })).not.toBeInTheDocument();
      fireEvent.click(within(detailsDialog).getAllByRole("button", { name: "Close" })[0]);
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    }

    expect(fetchedIds).toEqual(ids);
    expect(onConversationClick).not.toHaveBeenCalled();
    expect(onOffsetChange).not.toHaveBeenCalled();
    expect(onLimitChange).not.toHaveBeenCalled();
    expect(window.location.href).toBe(originalLocation);
  });

  it.each([
    { conversationId: null, permissions: ADMIN_PERMISSIONS },
    { conversationId: "restricted-conversation", permissions: OPERATOR_PERMISSIONS },
  ])("does not offer or fetch conversation details without an ID or permission: $conversationId", ({ conversationId, permissions }) => {
    const fetchDetails = vi.fn(() => HttpResponse.json(createConversationDetails()));
    server.use(http.get("/api/conversations/:id", fetchDetails));
    useAuthStore.setState({ permissions });
    renderWithProviders(
      <RecentRequestsTable {...PAGINATION_PROPS} accounts={[]} requests={[createRequestLogEntry({ conversationId })]} />,
    );
    const dialog = openRequestDetails();
    expect(within(dialog).queryByRole("button", { name: /View details for conversation/ })).not.toBeInTheDocument();
    expect(fetchDetails).not.toHaveBeenCalled();
  });

  it("closes the dialog when conversation ID button is clicked and fires handler", () => {
    const onConversationClick = vi.fn();
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        onConversationClick={onConversationClick}
        requests={[
          {
            id: 20,
            requestedAt: ISO,
            accountId: "acc-conv-click",
            planType: "plus",
            apiKeyName: "Key Conv",
            apiKeyId: "key-conv",
            requestId: "req-conv-click",
            requestKind: "normal",
            model: "gpt-5.1",
            requestedModel: null,
            source: null,
            serviceTier: null,
            requestedServiceTier: null,
            actualServiceTier: null,
            transport: "http",
            useragent: null,
            useragentGroup: null,
            clientIp: "10.0.0.1",
            conversationId: "conv_dialog_close_test",
            status: "ok",
            errorCode: null,
            errorMessage: null,
            ...NULL_FAILURE_METADATA,
            tokens: 1,
            inputTokens: 1,
            outputTokens: 0,
            outputTokensRaw: null,
            latencyFirstTokenMs: null,
            latencyQueueMs: null,
            cachedInputTokens: null,
            reasoningEffort: null,
            costUsd: 0,
            costBreakdown: null,
            latencyMs: 1,
          },
        ]}
      />,
    );

    const dialog = openRequestDetails();
    expect(within(dialog).getByText("conv_dialog_close_test")).toBeInTheDocument();

    const convButton = within(dialog).getByRole("button", { name: /Filter by conversation/i });
    fireEvent.click(convButton);

    expect(onConversationClick).toHaveBeenCalledWith("conv_dialog_close_test");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("renders conversation ID as plain text when no handler is provided", () => {
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[
          {
            id: 21,
            requestedAt: ISO,
            accountId: "acc-conv-text",
            planType: "plus",
            apiKeyName: "Key Text",
            apiKeyId: "key-text",
            requestId: "req-conv-text",
            requestKind: "normal",
            model: "gpt-5.1",
            requestedModel: null,
            source: null,
            serviceTier: null,
            requestedServiceTier: null,
            actualServiceTier: null,
            transport: "http",
            useragent: null,
            useragentGroup: null,
            clientIp: null,
            conversationId: "conv_plain_text_render",
            status: "ok",
            errorCode: null,
            errorMessage: null,
            ...NULL_FAILURE_METADATA,
            tokens: 1,
            inputTokens: 1,
            outputTokens: 0,
            outputTokensRaw: null,
            latencyFirstTokenMs: null,
            latencyQueueMs: null,
            cachedInputTokens: null,
            reasoningEffort: null,
            costUsd: 0,
            costBreakdown: null,
            latencyMs: 1,
          },
        ]}
      />,
    );

    const dialog = openRequestDetails();
    const textEl = within(dialog).getByText("conv_plain_text_render");
    expect(textEl).toBeInTheDocument();
    // Must be a <p>, not a button
    expect(textEl.tagName).toBe("P");
    expect(textEl).toHaveClass("truncate");
    expect(
      within(dialog).queryByRole("button", { name: /Filter by conversation/i }),
    ).not.toBeInTheDocument();
  });

  it("truncates long conversation IDs with title attribute in dialog", () => {
    const longId = "conv_this_is_a_very_very_very_very_long_conversation_id_that_would_overflow_a_half_width_column";
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        onConversationClick={vi.fn()}
        requests={[
          {
            id: 22,
            requestedAt: ISO,
            accountId: "acc-long-cid",
            planType: "plus",
            apiKeyName: "Key Long",
            apiKeyId: "key-long",
            requestId: "req-long-cid",
            requestKind: "normal",
            model: "gpt-5.1",
            requestedModel: null,
            source: null,
            serviceTier: null,
            requestedServiceTier: null,
            actualServiceTier: null,
            transport: "http",
            useragent: null,
            useragentGroup: null,
            clientIp: null,
            conversationId: longId,
            status: "ok",
            errorCode: null,
            errorMessage: null,
            ...NULL_FAILURE_METADATA,
            tokens: 1,
            inputTokens: 1,
            outputTokens: 0,
            outputTokensRaw: null,
            latencyFirstTokenMs: null,
            latencyQueueMs: null,
            cachedInputTokens: null,
            reasoningEffort: null,
            costUsd: 0,
            costBreakdown: null,
            latencyMs: 1,
          },
        ]}
      />,
    );

    const dialog = openRequestDetails();
    const convButton = within(dialog).getByRole("button", { name: /Filter by conversation/i });
    expect(convButton).toHaveAttribute("title", longId);
    expect(convButton).toHaveClass("truncate");
    expect(convButton.className).toMatch(/max-w-\[200px\]/);
  });

  it("truncates long no-handler conversation IDs with title attribute", () => {
    const longId = "conv_this_is_a_very_very_long_id_with_no_handler_that_would_overflow";
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[
          {
            id: 23,
            requestedAt: ISO,
            accountId: "acc-long-cid-nh",
            planType: "plus",
            apiKeyName: "Key Long NH",
            apiKeyId: "key-long-nh",
            requestId: "req-long-cid-nh",
            requestKind: "normal",
            model: "gpt-5.1",
            requestedModel: null,
            source: null,
            serviceTier: null,
            requestedServiceTier: null,
            actualServiceTier: null,
            transport: "http",
            useragent: null,
            useragentGroup: null,
            clientIp: null,
            conversationId: longId,
            status: "ok",
            errorCode: null,
            errorMessage: null,
            ...NULL_FAILURE_METADATA,
            tokens: 1,
            inputTokens: 1,
            outputTokens: 0,
            outputTokensRaw: null,
            latencyFirstTokenMs: null,
            latencyQueueMs: null,
            cachedInputTokens: null,
            reasoningEffort: null,
            costUsd: 0,
            costBreakdown: null,
            latencyMs: 1,
          },
        ]}
      />,
    );

    const dialog = openRequestDetails();
    const textEl = within(dialog).getByText(longId);
    expect(textEl.tagName).toBe("P");
    expect(textEl).toHaveClass("truncate");
    expect(textEl).toHaveAttribute("title", longId);
  });
});

describe("RecentRequestsTable account cell", () => {
  beforeEach(() => {
    useAuthStore.setState({ role: "admin", permissions: ["read", "write"], canWrite: true });
  });

  it.each(["openrouter", "claude", "openai_compatible"])("attributes %s rows and details to the provider", (kind) => {
    render(<RecentRequestsTable {...PAGINATION_PROPS} accounts={[]} requests={[{
      ...LAYOUT_REQUEST, accountId: null, modelSourceId: "src-provider", modelSourceKind: kind, modelSourceName: "Provider account",
    }]} />);
    expect(screen.getByText("Provider account")).toBeInTheDocument();
    expect(screen.queryByText("Unassigned")).not.toBeInTheDocument();
    const dialog = openRequestDetails();
    expect(within(dialog).getByText("Provider account")).toBeInTheDocument();
  });

  it("retains deleted provider identity", () => {
    render(<RecentRequestsTable {...PAGINATION_PROPS} accounts={[]} requests={[{
      ...LAYOUT_REQUEST, accountId: null, modelSourceId: "src-deleted", modelSourceName: null,
    }]} />);
    expect(screen.getByText("src-deleted")).toBeInTheDocument();
    expect(screen.queryByText("Unassigned")).not.toBeInTheDocument();
  });

  it("protects provider labels in privacy mode", () => {
    usePrivacyStore.setState({ blurred: true });
    try {
      render(<RecentRequestsTable {...PAGINATION_PROPS} accounts={[]} requests={[{
        ...LAYOUT_REQUEST, accountId: null, modelSourceId: "src-private", modelSourceName: "private@example.com",
      }]} />);
      expect(screen.getByText("private@example.com")).toHaveClass("privacy-blur");
      const dialog = openRequestDetails();
      expect(within(dialog).getByText("private@example.com").closest(".privacy-blur")).not.toBeNull();
    } finally {
      usePrivacyStore.setState({ blurred: false });
    }
  });

  it("keeps the privacy blur on email account labels", () => {
    usePrivacyStore.setState({ blurred: true });
    try {
      render(
        <RecentRequestsTable
          {...PAGINATION_PROPS}
          accounts={[{ accountId: "acc-layout", email: "layout@example.com" } as never]}
          requests={[LAYOUT_REQUEST]}
        />,
      );

      expect(screen.getByText("layout@example.com")).toHaveClass("privacy-blur");
    } finally {
      usePrivacyStore.setState({ blurred: false });
    }
  });

  it("shows Unassigned for an accountless row", () => {
    render(
      <RecentRequestsTable
        {...PAGINATION_PROPS}
        accounts={[]}
        requests={[{ ...LAYOUT_REQUEST, accountId: null, source: "limit_warmup" }]}
      />,
    );

    expect(screen.getByText("Unassigned")).toBeInTheDocument();
  });
});
