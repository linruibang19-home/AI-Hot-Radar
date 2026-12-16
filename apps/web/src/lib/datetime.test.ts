import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import {
  DISPLAY_TIMEZONE,
  dayHeading,
  dayKey,
  formatDate,
  formatDateTime,
  formatPublicationTime,
  formatShortDateTime,
  formatTime,
  formatToday,
  formatWeekday,
} from "./datetime";

describe("display timezone", () => {
  it("defaults to Asia/Shanghai", () => {
    expect(DISPLAY_TIMEZONE).toBe("Asia/Shanghai");
  });
});

describe("formatTime", () => {
  it("renders the local clock, not UTC", () => {
    // The bug this replaces: an article published at 16:25 Beijing time was
    // shown as "08:25", so an afternoon of news read as though nothing had
    // arrived since morning.
    expect(formatTime("2026-08-03T08:25:00Z")).toBe("16:25");
  });

  it("handles a timestamp that already carries an offset", () => {
    expect(formatTime("2026-08-03T16:25:00+08:00")).toBe("16:25");
  });

  it("renders midnight as 00:00, not 24:00", () => {
    expect(formatTime("2026-08-02T16:00:00Z")).toBe("00:00");
  });

  it("returns a placeholder for missing or unparseable input", () => {
    expect(formatTime(undefined)).toBe("--:--");
    expect(formatTime(null)).toBe("--:--");
    expect(formatTime("not a date")).toBe("--:--");
  });
});

describe("formatPublicationTime", () => {
  it("uses the observed time for undated papers without claiming publication", () => {
    expect(formatPublicationTime("arxiv-cs-lg", null, "2026-08-12T04:29:00Z")).toBe("12:29");
  });

  it("does not invent minute precision for arXiv daily batches", () => {
    expect(formatPublicationTime("arxiv-cs-lg", "2026-08-12T04:00:00Z")).toBe("当日发布");
  });

  it("keeps precise publisher timestamps for regular sources", () => {
    expect(formatPublicationTime("nvidia-blog", "2026-08-12T04:29:00Z")).toBe("12:29");
  });
});

describe("dayKey", () => {
  it("uses the local calendar date", () => {
    expect(dayKey("2026-08-03T08:25:00Z")).toBe("2026-08-03");
  });

  it("rolls to the next day past 16:00 UTC", () => {
    // 2026-08-03T16:30Z is already 2026-08-04 in Beijing. Slicing the ISO
    // string filed it under the 3rd, so late-evening items landed in the wrong
    // day section.
    expect(dayKey("2026-08-03T16:30:00Z")).toBe("2026-08-04");
  });

  it("keeps the same day just before the boundary", () => {
    expect(dayKey("2026-08-03T15:59:00Z")).toBe("2026-08-03");
  });

  it("returns null rather than a fake date", () => {
    expect(dayKey(undefined)).toBeNull();
    expect(dayKey("")).toBeNull();
    expect(dayKey("garbage")).toBeNull();
  });
});

describe("formatWeekday", () => {
  it("names the weekday of a display-timezone key", () => {
    expect(formatWeekday("2026-08-03")).toBe("周一");
  });

  it("does not shift the key it is given", () => {
    // The key already carries the display-timezone date; converting it again
    // would move it back a day.
    expect(formatWeekday("2026-08-04")).toBe("周二");
  });

  it("returns empty for a malformed key", () => {
    expect(formatWeekday("nope")).toBe("");
  });
});

describe("formatDateTime", () => {
  it("renders date and time in the display timezone", () => {
    expect(formatDateTime("2026-08-03T09:12:53Z")).toBe("2026-08-03 17:12");
  });

  it("crosses the date boundary correctly", () => {
    expect(formatDateTime("2026-08-03T16:30:00Z")).toBe("2026-08-04 00:30");
  });

  it("falls back to a dash", () => {
    expect(formatDateTime(null)).toBe("—");
  });
});

describe("formatShortDateTime", () => {
  it("drops the year for dense tables", () => {
    expect(formatShortDateTime("2026-08-03T09:12:00Z")).toBe("08-03 17:12");
  });
});

describe("formatToday", () => {
  it("ends with the weekday", () => {
    // 首页大标题长期缺了这一段：调用方按「星期三」写死了 `.slice(2)`，而表已经
    // 改成「周三」，切完是空串，线上显示成「2026年8月19日星期」。这里断言整串，
    // 一旦星期没跟上就会失败。
    expect(formatToday(new Date("2026-08-19T02:00:00Z"))).toBe("2026年8月19日 周三");
  });

  it("uses the display timezone, not the server's UTC clock", () => {
    // 北京时间 8-20 07:30，UTC 还停在 8-19。按 UTC 渲染会把标题写成前一天。
    expect(formatToday(new Date("2026-08-19T23:30:00Z"))).toBe("2026年8月20日 周四");
  });
});

describe("formatDate", () => {
  it("returns the local calendar date", () => {
    expect(formatDate("2026-08-03T16:30:00Z")).toBe("2026-08-04");
  });

  it("says so when there is no date", () => {
    expect(formatDate(undefined)).toBe("时间未知");
  });
});

/**
 * One weekday table for the whole site.
 *
 * There were two, in different forms: this module held "周三" and
 * `components/Timeline.tsx` held "星期三". Neither was wrong on its own; having
 * two was. Nothing pointed at the discrepancy until the home page reused this
 * module's value and stripped a prefix written for the other form, leaving the
 * site's largest heading as "2026年8月19日星期" with nothing after it.
 */
describe("dayHeading", () => {
  it("takes its weekday from the shared table", () => {
    expect(dayHeading("2026-08-19")).toEqual({ date: "8月19日", weekday: "周三" });
    expect(dayHeading("2026-08-19").weekday).toBe(formatWeekday("2026-08-19"));
  });

  it("drops the leading zero the way the feed heading reads", () => {
    expect(dayHeading("2026-01-03").date).toBe("1月3日");
  });

  it("degrades to the raw key rather than throwing", () => {
    // `dayKey()` only ever produces valid keys, but the heading renders whatever
    // the API grouped by; throwing here would take out the whole feed.
    expect(dayHeading("nope")).toEqual({ date: "nope", weekday: "" });
  });

  it.each(["Timeline.tsx", "ItemsFeed.tsx"])("%s keeps no table of its own", (file) => {
    // 断言的是数组字面量而不是「星期三」这三个字：那两个文件的注释里就写着它们，
    // 一条会被自己的说明文字误伤的断言，下次有人改注释时就会被删掉。
    //
    // 行为断言不足以守住这条：新加一份今天恰好一致的本地表照样能通过。
    const source = readFileSync(
      fileURLToPath(new URL(`../components/${file}`, import.meta.url)),
      "utf8",
    );

    expect(source).not.toMatch(/=\s*\[\s*"(星期|周)日"/);
  });
});
