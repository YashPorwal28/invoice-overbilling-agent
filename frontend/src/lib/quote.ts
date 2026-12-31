/**
 * Splits clause text around a quote, treating any run of whitespace as one space, as the
 * engine's quote check does. Returns null when the quote is not in the text.
 */
export function findQuote(text: string, quote: string) {
  const words = quote.trim().split(/\s+/);
  if (words[0] === "") return null;
  const pattern = words.map((word) => word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("\\s+");
  const match = new RegExp(pattern).exec(text);
  if (!match) return null;
  const end = match.index + match[0].length;
  return { before: text.slice(0, match.index), match: match[0], after: text.slice(end) };
}
