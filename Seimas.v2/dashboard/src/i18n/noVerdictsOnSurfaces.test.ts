import { describe, expect, it } from "vitest";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";

/**
 * §3.1 and §3.6: no composite, no composite-derived rank, and no import path
 * from a public page to an aggregation function.
 *
 * The recon table listed seven surfaces that rendered the composite. This is
 * that table as an assertion, plus the guard that stops a new one appearing:
 * a page component that cannot import the aggregation cannot render it.
 */
const SRC = join(__dirname, "..");

const DEAD =
  /MpSelector|Header\.tsx/;

function sourceFiles(dirs: string[]): string[] {
  const out: string[] = [];
  const walk = (dir: string) => {
    for (const entry of readdirSync(dir)) {
      const full = join(dir, entry);
      if (statSync(full).isDirectory()) {
        if (!["ui", "stories", "figma"].includes(entry)) walk(full);
      } else if (/\.tsx?$/.test(entry) && !/\.test\./.test(entry) && !DEAD.test(full)) {
        out.push(full);
      }
    }
  };
  dirs.forEach((d) => walk(join(SRC, d)));
  return out;
}

// Evaluation TST-01: `100 - (mp.attendance ?? 0)` slipped past the first
// version, which wanted an identifier straight after the minus.
const METRIC_COMPLEMENT = /\b100(?:\.0)?\s*-\s*\(*\s*[A-Za-z_$][\w$]*(?:\??\.[A-Za-z_$][\w$]*)*/;

// A member's attendance, loyalty or vote count defaulted to zero. `vote_count`
// counts only on a member-shaped receiver: sessions also carry a vote_count,
// and a session's count of votes is a different fact.
const MEMBER_FIGURE_ZERO = new RegExp(
  [
    String.raw`\b(?:attendance|attendance_percentage|party_loyalty|total_votes_cast|vote_count)\s*:\s*0(?![.\d])`,
    String.raw`\b(?:attendance|attendance_percentage|party_loyalty|total_votes_cast)\s*(?:\?\?|\|\|)\s*0(?![.\d])`,
    String.raw`\b(?:mp|m|member|row|p)\??\.vote_count\s*(?:\?\?|\|\|)\s*0(?![.\d])`,
  ].join("|"),
);

const code = (f: string) =>
  readFileSync(f, "utf8").replace(/\/\*[\s\S]*?\*\//g, "").replace(/^\s*\/\/.*$/gm, "");

describe("no verdict reaches a surface", () => {
  // Every directory that ships code to a page, not only the four where the
  // earlier incidents happened (evaluation TST-01: a guard scoped to the
  // incident's file misses the same thing one folder over).
  const files = sourceFiles(["views", "components", "utils", "services", "hooks", "lib", "data", "native", "a11y", "i18n"]);

  it("finds the surfaces to check", () => {
    expect(files.length).toBeGreaterThan(30);
  });

  // One assertion per thing the recon table said had to go.
  it.each([
    ["the composite score", /finalIntegrityScore|final_integrity_score/],
    ["its base-risk inputs", /baseRiskScore|baseRiskPenalty|base_risk_score/],
    ["the integrity dimension", /["']integrity["']/],
    ["the RPG alignment label", /Lawful Good|["']alignment["']\s*:/],
    ["xp and levels", /\bxp_next_level\b|\bxp_current_level\b/],
    ["artifacts", /["']artifacts["']/],
    ["the heroes/watchlist endpoint", /heroes-villains|getAccountabilitySnapshot/],
    ["a composite-derived rank", /integrity_score|risk_score/],
    // Named composites are the easy half. This catches one invented in place:
    // a „Skaidrumo indeksas" panel ranked members by `100 - attendance`, under
    // a label describing something else, and no keyword search would have
    // found it.
    ["any locally invented metric complement", METRIC_COMPLEMENT],
  ])("renders no %s", (_label, pattern) => {
    const offenders = files.filter((f) => pattern.test(code(f)));
    expect(offenders.map((f) => f.replace(SRC, "src"))).toEqual([]);
  });

  // Evaluation TST-04: the members-list search once mapped every hit to
  // `attendance: 0, vote_count: 0`, and `?? 0` turned a missing figure into a
  // measured zero in several places. The shape, not one spelling: a member
  // figure defaulted to zero by a literal, `??` or `||`.
  it("defaults no member figure to zero", () => {
    const offenders = files.filter((f) => MEMBER_FIGURE_ZERO.test(code(f)));
    expect(offenders.map((f) => f.replace(SRC, "src"))).toEqual([]);
  });

  it("recognises a zeroed member figure in each of its shapes", () => {
    for (const bad of [
      "attendance: 0,", "vote_count: 0 }", "attendance_percentage ?? 0",
      "mp?.vote_count ?? 0", "row.metrics.party_loyalty || 0", "m.total_votes_cast ?? 0",
    ]) expect(MEMBER_FIGURE_ZERO.test(bad), bad).toBe(true);
    for (const ok of [
      "attendance ?? null", "session.vote_count ?? 0", "attendance: 0.5", "vote_count: 10",
    ]) expect(MEMBER_FIGURE_ZERO.test(ok), ok).toBe(false);
  });

  it("recognises a complement of any metric, not only attendance", () => {
    expect(METRIC_COMPLEMENT.test("100 - attendance")).toBe(true);
    expect(METRIC_COMPLEMENT.test("100.0 - party_loyalty_pct")).toBe(true);
    expect(METRIC_COMPLEMENT.test("100 - row.metrics.visibility")).toBe(true);
    expect(METRIC_COMPLEMENT.test("100 - (mp.attendance ?? 0)")).toBe(true);
    expect(METRIC_COMPLEMENT.test("100 - profile?.metrics.attendance_percentage")).toBe(true);
    expect(METRIC_COMPLEMENT.test("100 - 2")).toBe(false);
    expect(METRIC_COMPLEMENT.test("1100 - width")).toBe(false);
  });

  it("no page component imports an aggregation function", () => {
    // §3.6 as an import-graph guard rather than a naming convention: a view
    // that cannot reach the aggregation cannot accidentally surface it.
    // Views and the components they render: the profile once reached
    // forensicBreakdownToFlags through components/MpProfileCard (TST-01).
    const views = sourceFiles(["views", "components"]);
    const banned = /from ["'][^"']*forensicBreakdownToFlags["']|aggregate|compositeScore/;
    const offenders = views.filter((f) => banned.test(code(f)));
    expect(offenders.map((f) => f.replace(SRC, "src"))).toEqual([]);
  });

  it("keeps exactly the five dimensions", async () => {
    const { CIVIC_DIMENSION_ORDER } = await import("../utils/mpLegacyDimensions");
    expect(CIVIC_DIMENSION_ORDER).toHaveLength(5);
  });
});
