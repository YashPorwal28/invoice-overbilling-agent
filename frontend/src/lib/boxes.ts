import type { LineBox } from "./types";

const PAD_X = 0.008;
const PAD_Y = 0.006;

/** Grows each box off its text, stopping halfway to the neighbouring line. */
export function padBoxes(boxes: LineBox[]): LineBox[] {
  return boxes.map((box) => {
    const gaps = boxes
      .filter((other) => other !== box && other.page === box.page)
      .map((other) => Math.max(other.y0 - box.y1, box.y0 - other.y1))
      .filter((gap) => gap >= 0);
    const padY = Math.min(PAD_Y, ...gaps.map((gap) => gap / 2));
    return {
      ...box,
      x0: Math.max(0, box.x0 - PAD_X),
      x1: Math.min(1, box.x1 + PAD_X),
      y0: box.y0 - padY,
      y1: box.y1 + padY,
    };
  });
}
