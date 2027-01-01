import { DECISION, ERROR_TYPE, STATUS } from "./labels";

// The API's pattern and limits: a value outside them would be refused, not ignored.
const IDENTIFIER = /^[A-Za-z0-9_-]{1,64}$/;
export const SEARCH_LENGTH = 100;
const MAX_OFFSET = 1_000_000;

export const isInvoiceId = (value: string) => IDENTIFIER.test(value);

export function queueFilters(params: Record<string, string | string[] | undefined>) {
  const param = (name: string) => (typeof params[name] === "string" ? params[name] : "");
  const oneOf = (name: string, known: object) =>
    Object.hasOwn(known, param(name)) ? param(name) : "";
  return {
    values: {
      status: oneOf("status", STATUS),
      decision: oneOf("decision", DECISION),
      supplier: isInvoiceId(param("supplier")) ? param("supplier") : "",
      error_type: oneOf("error_type", ERROR_TYPE),
      q: param("q").replaceAll("\0", "").slice(0, SEARCH_LENGTH),
    },
    offset: Math.min(MAX_OFFSET, Math.max(0, Number.parseInt(param("offset"), 10) || 0)),
  };
}
