import { describe, expect, test } from "vitest";

import type { Digest, Finding, FindingsResponse, Health } from "../api/types";
import { coverage, groupDetections, headline } from "./now";

const quiet: FindingsResponse = { sensorium: "active", gap_count: 0, gaps: [], findings: [], streams: [], queue: { shed_total: 0 } };
const digest: Digest = { degraded_reasons: [], auto_investigations: [], rollback_points: [] };
const read = <T,>(data: T) => ({ data, readAt: 1 });
const ready: Health = { recorder: { enabled: true, state: "ready" }, memory: { enabled: true, healthy: true, state: "ready" } };
const ok = read(ready);
const f = (id: string, t: number, object = "web-1", severity = "warning"): Finding => ({
  id, playbook: "CrashLoopBackOff", namespace: "shop", object, severity, first_seen: t, fired_at: t, evidence: `e-${id}`,
});

describe("headline", () => {
  test.each(["disabled", "starting", "stopped", "reconnecting"])("%s with nothing found is never clear", (sensorium) => {
    expect(headline(read({ ...quiet, sensorium }), read(digest), ok).text).toBe("Nothing detected, but the picture is incomplete");
  });

  test("gaps, a degraded digest, an unread digest or a stale read each make it incomplete", () => {
    expect(headline(read({ ...quiet, gap_count: 1, gaps: ["x"] }), read(digest), ok).complete).toBe(false);
    expect(headline(read(quiet), read({ ...digest, degraded_reasons: ["y"] }), ok).reasons).toContain("y");
    expect(headline(read(quiet), { error: "503" }, ok).complete).toBe(false);
    expect(headline({ ...read(quiet), error: "timeout" }, read(digest), ok).complete).toBe(false);
  });

  test("an incomplete picture always says why", () => {
    expect(headline(read({ ...quiet, sensorium: "starting" }), read(digest), ok).reasons).toHaveLength(1);
  });

  test("a failed findings read is not an empty list", () => {
    expect(headline({ error: "500" }, read(digest), ok).text).toBe("Detections could not be read");
  });

  test("before both sources have answered nothing is claimed", () => {
    expect(headline({}, read(digest), ok).text).toBe("Reading…");
    expect(headline(read(quiet), {}, ok).text).toBe("Reading…");
  });

  test("a complete empty read claims only what the server holds", () => {
    expect(headline(read(quiet), read(digest), ok)).toEqual({ text: "No detections held by this server", complete: true, reasons: [] });
  });

  test("rows are counted, one or many", () => {
    expect(headline(read({ ...quiet, findings: [f("a", 1), f("b", 2)] }), read(digest), ok).text).toBe("1 detection held by this server");
    expect(headline(read({ ...quiet, gap_count: 1, gaps: ["x"], findings: [f("a", 1), f("c", 3, "web-2")] }), read(digest), ok).text).toBe(
      "2 detections, and the picture is incomplete",
    );
  });

  test.each([
    [{ error: "timeout" }, "Server status could not be read: timeout"],
    [{ ...ok, error: "timeout" }, "Server status could not be refreshed: timeout"],
    [read({ recorder: { enabled: false, state: "connecting" } }), "The flight recorder is not recording (connecting)."],
    [read({ recorder: { enabled: true, state: "ready", lost_while_down: 3 } }), "The flight recorder lost 3 events while it was down."],
  ])("server status %j makes it incomplete", (health, reason) => {
    const top = headline(read(quiet), read(digest), health);
    expect(top).toMatchObject({ complete: false, text: "Nothing detected, but the picture is incomplete" });
    expect(top.reasons).toContain(reason);
  });

  test("nothing is claimed before the server status has answered", () => {
    expect(headline(read(quiet), read(digest), {}).text).toBe("Reading…");
  });
});

describe("groupDetections", () => {
  test("a repeat inside the cooldown leads to the investigation the first firing opened", () => {
    expect(groupDetections([f("a", 100), f("b", 700), f("c", 1899)])[0].investigationId).toBe("a");
    expect(groupDetections([f("a", 100), f("b", 700), f("c", 1900), f("d", 2000)])[0].investigationId).toBe("c");
  });

  test("a repeat the digest names as investigated is preferred", () => {
    expect(groupDetections([f("a", 100), f("b", 700)], new Set(["auto-b"]))[0].investigationId).toBe("b");
  });

  test("repeats of one playbook on one object are one row", () => {
    const rows = groupDetections([f("a", 1), f("b", 2), f("c", 3, "web-2")]);
    expect(rows).toHaveLength(2);
    expect(rows[0].object).toBe("web-2");
    expect(rows.find((r) => r.object === "web-1")).toMatchObject({ count: 2, latestId: "b", firstSeen: 1, lastSeen: 2, evidence: "e-b" });
  });

  test("a later prediction does not hide a failure that already happened", () => {
    const [row] = groupDetections([f("a", 1, "web-1", "warning"), f("b", 2, "web-1", "predicted")]);
    expect(row).toMatchObject({ predicted: false, severity: "warning" });
  });
});

describe("coverage", () => {
  const health: Health = { recorder: { enabled: true, state: "ready" }, memory: { enabled: true, healthy: false, state: "ready" } };

  test("logs are never claimed as seen", () => {
    expect(coverage(read(quiet), read(digest), { error: "x" })).toContainEqual({ label: "Logs", value: "Not checked", level: "unknown" });
  });

  test("connected is not the same as working", () => {
    expect(coverage(read(quiet), read(digest), read(health))).toContainEqual({ label: "Memory", value: "Not working as expected", level: "attention" });
  });

  test.each([
    [{ enabled: false, healthy: true, state: "sqlite" }, "Off (sqlite)", "unknown"],
    [{ enabled: false, healthy: false, state: "connecting" }, "Not running (connecting)", "attention"],
    [{ enabled: true, healthy: true, state: "ready" }, "Working", "ok"],
  ])("memory %j reads as %s", (status, value, level) => {
    expect(coverage(read(quiet), read(digest), read({ ...health, memory: status }))).toContainEqual({ label: "Memory", value, level });
  });

  test("a stale read says nothing is known rather than repeating the last good value", () => {
    const rows = coverage({ ...read(quiet), error: "timeout" }, read(digest), { ...read(health), error: "timeout" });
    expect(rows.filter((r) => r.level === "ok")).toEqual([]);
  });

  test("dropped observations are shown", () => {
    expect(coverage(read({ ...quiet, queue: { shed_total: 4 } }), read(digest), read(health))).toContainEqual({
      label: "Observations", value: "4 dropped", level: "attention",
    });
  });
});
