import { describe, expect, it } from "vitest";

import { isWeeklyReset } from "@/features/accounts/reset-events";
import { createQuotaResetEvent } from "@/test/mocks/factories";

describe("isWeeklyReset", () => {
  it.each(["primary", "secondary"])("uses duration for a %s limit", (window) => {
    expect(isWeeklyReset(createQuotaResetEvent({ window, windowMinutes: 10_080 }))).toBe(true);
    expect(isWeeklyReset(createQuotaResetEvent({ window, windowMinutes: 43_200 }))).toBe(false);
  });
});
