import { describe, expect, it } from "vitest";
import { decimal, isPositive, money } from "./format";
import { apiPath, sameOrigin } from "./proxy";
import { findQuote } from "./quote";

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

  it("forwards only paths that stay under /api/", () => {
    expect(apiPath(["invoices", "inv-1", "pages", "1.png"])).toBe("/api/invoices/inv-1/pages/1.png");
    expect(apiPath(["..", "health"])).toBeNull();
    expect(apiPath(["invoices/../../health"])).toBeNull();
  });
});
