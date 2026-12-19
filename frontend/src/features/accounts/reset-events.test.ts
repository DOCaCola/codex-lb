import { describe, expect, it } from "vitest";

import { groupResetEvents, isRoutineRefill } from "@/features/accounts/reset-events";
import { createQuotaResetEvent } from "@/test/mocks/factories";

describe("groupResetEvents", () => {
  it("puts the limits one snapshot reset for the same reason in one row, the weekly one first", () => {
    const rows = groupResetEvents([
      createQuotaResetEvent({ id: "five", kind: "announced", announcementId: "a", window: "primary", windowMinutes: 300, observedAt: "2026-12-03T07:38:20Z" }),
      createQuotaResetEvent({ id: "week", kind: "announced", announcementId: "a", observedAt: "2026-12-03T07:38:00Z" }),
      createQuotaResetEvent({ id: "later", kind: "redeemed", observedAt: "2026-12-04T22:58:00Z" }),
    ]);

    expect(rows.map((row) => [row.kind, row.events.map((event) => event.id)])).toEqual([
      ["redeemed", ["later"]],
      ["announced", ["week", "five"]],
    ]);
  });

  it("keeps resets of different kinds, and repeated resets of one limit, apart", () => {
    const rows = groupResetEvents([
      createQuotaResetEvent({ id: "scheduled", window: "primary", windowMinutes: 300, observedAt: "2026-12-03T07:37:50Z" }),
      createQuotaResetEvent({ id: "surprise", kind: "unexpected", observedAt: "2026-12-03T07:38:00Z" }),
      createQuotaResetEvent({ id: "again", kind: "unexpected", observedAt: "2026-12-03T07:38:30Z" }),
    ]);

    expect(rows.map((row) => row.events.map((event) => event.id))).toEqual([["again"], ["surprise"], ["scheduled"]]);
  });
});

describe("isRoutineRefill", () => {
  it("is a 5h limit refilling on schedule", () => {
    expect(isRoutineRefill(createQuotaResetEvent({ window: "primary", windowMinutes: 300 }))).toBe(true);
    expect(isRoutineRefill(createQuotaResetEvent())).toBe(false);
    expect(isRoutineRefill(createQuotaResetEvent({ window: "primary", windowMinutes: 300, kind: "redeemed" }))).toBe(false);
  });
});
