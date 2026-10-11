import { describe, expect, it } from "vitest";
import { buildRunsQuery, rangeToParams } from "@/lib/api/simulator";

describe("buildRunsQuery", () => {
  it("is empty with no filters", () => {
    expect(buildRunsQuery({})).toBe("");
  });

  it("repeats multi-value filters and keeps a stable order", () => {
    expect(
      buildRunsQuery({ languages: ["hi", "mr"], verdicts: ["fail", "warn"], statuses: ["completed"] }),
    ).toBe("?language=hi&language=mr&status=completed&verdict=fail&verdict=warn");
  });

  it("encodes values and skips empty ones", () => {
    expect(buildRunsQuery({ createdBy: "a+b@x.com", agentId: "", languages: [] })).toBe(
      "?created_by=a%2Bb%40x.com",
    );
  });

  it("passes dates, limit and offset through", () => {
    expect(
      buildRunsQuery({
        dateFrom: "2026-10-01T00:00:00.000Z",
        dateTo: "2026-10-02T23:59:59.999Z",
        limit: 20,
        offset: 40,
      }),
    ).toBe(
      "?date_from=2026-10-01T00%3A00%3A00.000Z&date_to=2026-10-02T23%3A59%3A59.999Z&limit=20&offset=40",
    );
  });

  it("keeps offset 0 and limit as numbers", () => {
    expect(buildRunsQuery({ limit: 20, offset: 0 })).toBe("?limit=20&offset=0");
  });
});

describe("rangeToParams", () => {
  it("is empty without a range", () => {
    expect(rangeToParams(null)).toEqual({});
  });

  it("turns local day bounds into the UTC instants the API compares against", () => {
    const from = new Date(2026, 9, 11, 0, 0, 0, 0);
    const to = new Date(2026, 9, 11, 23, 59, 59, 999);
    expect(rangeToParams({ from, to })).toEqual({
      dateFrom: from.toISOString(),
      dateTo: to.toISOString(),
    });
  });

  it("ignores an incomplete range", () => {
    expect(rangeToParams({ from: new Date(), to: null })).toEqual({});
  });
});
