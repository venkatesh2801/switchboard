import { expect, test } from "vitest";
import { count, duration, money, share, ticks } from "../src/format";

test("money keeps two useful digits below a dollar", () => {
  expect([0, 0.0000251, 0.043, 0.5, 1234.5].map(money)).toEqual([
    "$0.00",
    "$0.000025",
    "$0.043",
    "$0.50",
    "$1,234.50",
  ]);
  expect(money("0.00002500")).toBe("$0.000025");
});

test("large counts and slow replies get shorter", () => {
  expect([0, 9999, 12_900].map(count)).toEqual(["0", "9,999", "12.9K"]);
  expect([12, 999, 1840, 12_400].map(duration)).toEqual(["12 ms", "999 ms", "1.8 s", "12 s"]);
});

test("a share is 0% or 100% only if that is exact", () => {
  expect(share(0, 0)).toBe("0%");
  expect(share(0, 9)).toBe("0%");
  expect(share(1, 5000)).toBe("under 0.1%");
  expect(share(1, 30)).toBe("3.3%");
  expect(share(1, 4)).toBe("25%");
  expect(share(4999, 5000)).toBe("over 99.9%");
  expect(share(9, 9)).toBe("100%");
});

test.each([
  [0, false, [0, 1]],
  [2, true, [0, 1, 2]],
  [690, true, [0, 200, 400, 600, 800]],
  [0.047, false, [0, 0.02, 0.04, 0.06]],
  [1, false, [0, 0.25, 0.5, 0.75, 1]],
])("the side of a chart up to %s", (highest, onlyWhole, expected) => {
  expect(ticks(highest, onlyWhole)).toEqual(expected);
});
