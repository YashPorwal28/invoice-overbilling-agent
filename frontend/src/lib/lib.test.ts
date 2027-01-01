import { NextRequest } from "next/server";
import { describe, expect, it, vi } from "vitest";
import { submissionKey } from "./api";
import { isInvoiceId, queueFilters } from "./filters";
import { decimal, isPositive, money } from "./format";
import { padBoxes } from "./boxes";
import { latestReports } from "./evals";
import { openQuestionLabel } from "./labels";
import { METRICS } from "./metrics";
import { allowedHost, apiPath, readLimited, sameOrigin } from "./proxy";
import { proxy } from "../proxy";
import { findQuote } from "./quote";
import type { EvalSummary, Metrics } from "./types";

describe("money", () => {
  it("groups and pads without going through a float", () => {
    expect(money("5700")).toBe("5,700.00");
    expect(money("90071992547409.93")).toBe("90,071,992,547,409.93");
    expect(money("0.8450")).toBe("0.845");
    expect(money("-72.00")).toBe("−72.00");
    expect(money("-0.00")).toBe("0.00");
  });

  it("keeps the scale of quantities and tells zero from an amount", () => {
    expect(decimal("1200")).toBe("1,200");
    expect(isPositive("0.00")).toBe(false);
    expect(isPositive("0.01")).toBe(true);
  });
});

describe("queue filters", () => {
  const read = (params: Record<string, string | string[]>) => queueFilters(params);

  it("keeps the values the API accepts", () => {
    const valid = {
      status: "needs_review",
      decision: "dispute",
      supplier: "SUP-001",
      error_type: "over_cap",
      q: "INV 7",
    };
    expect(read({ ...valid, offset: "50" })).toEqual({ values: valid, offset: 50 });
  });

  it("drops the ones it would refuse", () => {
    const { values, offset } = read({
      status: "paid",
      decision: "toString",
      supplier: "../etc",
      error_type: ["over_cap", "over_cap"],
      q: `a\0${"b".repeat(200)}`,
      offset: "99999999",
    });
    expect(values).toEqual({
      status: "",
      decision: "",
      supplier: "",
      error_type: "",
      q: `a${"b".repeat(99)}`,
    });
    expect(offset).toBe(1_000_000);
  });

  it("tells an invoice id from a malformed address", () => {
    expect(isInvoiceId("UPL-0a1b2c3d4e")).toBe(true);
    for (const bad of ["INV.0001", "%E0%A4%A", "a b", "", "x".repeat(65)]) {
      expect(isInvoiceId(bad)).toBe(false);
    }
  });
});

it("makes a submission key where randomUUID is missing, as on plain http", () => {
  vi.stubGlobal("crypto", { getRandomValues: crypto.getRandomValues.bind(crypto) });
  const [first, second] = [submissionKey(), submissionKey()];
  vi.unstubAllGlobals();
  expect(first).toMatch(/^[0-9a-f]{32}$/);
  expect(second).not.toBe(first);
});

describe("findQuote", () => {
  const clause = "2.1  Price. Orders of 500 units\nor more: USD 11.40 (each).";

  it("matches across different whitespace and returns the text as written", () => {
    const found = findQuote(clause, "500 units or   more: USD 11.40 (each)");
    expect(found?.match).toBe("500 units\nor more: USD 11.40 (each)");
    expect((found?.before ?? "") + found?.match + found?.after).toBe(clause);
  });

  it("does not match a changed figure or different case", () => {
    expect(findQuote(clause, "USD 11.4O (each)")).toBeNull();
    expect(findQuote(clause, "orders of 500 units")).toBeNull();
  });
});

describe("proxy", () => {
  it("accepts a POST only from the host it was served on", () => {
    expect(sameOrigin("http://127.0.0.1:3101", "127.0.0.1:3101")).toBe(true);
    expect(sameOrigin("http://localhost:3101", "127.0.0.1:3101")).toBe(false);
    expect(sameOrigin("https://evil.example", "127.0.0.1:3101")).toBe(false);
    expect(sameOrigin("null", "127.0.0.1:3101")).toBe(false);
    expect(sameOrigin(null, "127.0.0.1:3101")).toBe(false);
  });

  it("serves only the listed host names, so a rebound name gets nothing", () => {
    expect(allowedHost("127.0.0.1:3101", undefined)).toBe(true);
    expect(allowedHost("LocalHost:3101", undefined)).toBe(true);
    expect(allowedHost("rebound.example:3101", undefined)).toBe(false);
    expect(allowedHost("127.0.0.1:3111", undefined)).toBe(false);
    expect(allowedHost(null, undefined)).toBe(false);
    expect(allowedHost("checker.internal", "checker.internal, 10.0.0.5:80")).toBe(true);
    expect(allowedHost("localhost:3101", "checker.internal")).toBe(false);
  });

  it("refuses a rebound host name on pages as well as the API", () => {
    const status = (path: string, host: string) =>
      proxy(new NextRequest(`http://web${path}`, { headers: { host } })).status;
    for (const path of ["/", "/evals", "/invoices/INV-0001", "/api/invoices"]) {
      expect(status(path, "rebound.example:3101")).toBe(403);
      expect(status(path, "127.0.0.1:3101")).toBe(200);
    }
  });

  it("stops reading a body at the limit, declared or not", async () => {
    const post = (body: BodyInit, headers: Record<string, string> = {}) =>
      new Request("http://web/api", { method: "POST", body, headers });
    const streamed = new ReadableStream({
      pull: (controller) => controller.enqueue(new Uint8Array(4)),
    });
    const endless = new Request("http://web/api", {
      method: "POST",
      body: streamed,
      duplex: "half",
    } as RequestInit);

    expect(await readLimited(post("abcd"), 4)).toEqual(new TextEncoder().encode("abcd"));
    expect(await readLimited(post("abcde"), 4)).toBeNull();
    expect(await readLimited(post("a", { "content-length": "5" }), 4)).toBeNull();
    expect(await readLimited(endless, 10)).toBeNull();
  });

  it("forwards only paths that stay under /api/", () => {
    expect(apiPath(["invoices", "inv-1", "pages", "1.png"])).toBe("/api/invoices/inv-1/pages/1.png");
    expect(apiPath(["..", "health"])).toBeNull();
    expect(apiPath(["invoices/../../health"])).toBeNull();
  });
});

describe("padBoxes", () => {
  const box = (line_no: number, y0: number, y1: number) => ({
    line_no,
    page: 1,
    x0: 0.1,
    x1: 0.9,
    y0,
    y1,
  });

  it("grows a box clear of its text but at most halfway to the next row", () => {
    const [first, second, alone] = padBoxes([
      box(1, 0.3, 0.31),
      box(2, 0.314, 0.324),
      box(3, 0.5, 0.51),
    ]);
    expect(first.y1).toBeCloseTo(0.312);
    expect(second.y0).toBeCloseTo(0.312);
    expect(alone.y0).toBeCloseTo(0.494);
    expect(alone.y1).toBeCloseTo(0.516);
    expect(alone.x0).toBeCloseTo(0.092);
  });
});

describe("evaluation reports", () => {
  const report = (id: string, date: string, complete: boolean, variant = "agent", n = 110) =>
    ({ id, date, complete, variant, n, split: "dev", provider: "openai" }) as EvalSummary;

  it("takes the newest complete report, or the newest if none is complete", () => {
    const picked = latestReports([
      report("old", "2026-01-01", true),
      report("newer", "2026-02-01", true),
      report("stopped", "2026-03-01", false),
      report("partial-1", "2026-01-01", false, "single_prompt"),
      report("partial-2", "2026-02-01", false, "single_prompt"),
    ]);
    expect(picked.map((r) => r.id).sort()).toEqual(["newer", "partial-2"]);
  });

  it("keeps a full run over a newer one of only a few invoices", () => {
    const picked = latestReports([
      report("full", "2026-01-01", true),
      report("first-ten", "2026-02-01", true, "agent", 10),
    ]);
    expect(picked.map((r) => r.id)).toEqual(["full"]);
  });

  it("shows a measure the report lacks as not measured", () => {
    const holds = METRICS.find((m) => m.label.startsWith("Payable"));
    expect(holds?.show({} as Metrics)).toEqual({ text: "Not measured" });
  });

  it("shows a rate over nothing as n/a", () => {
    const rate = { value: null, numerator: 0, denominator: 0, interval: null };
    const metric = METRICS.find((m) => m.label === "Overbilled invoices: precision")!;
    const precision = metric.show({ invoice_precision: rate } as Metrics);
    expect(precision).toEqual({ text: "n/a" });
  });
});

it("gives every open-question code a plain label", () => {
  expect(openQuestionLabel("budget_exhausted")).toBe("Spending limit reached");
  expect(openQuestionLabel("some_new_code")).toBe("Some new code");
});
