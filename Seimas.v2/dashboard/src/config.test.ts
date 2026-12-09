import { describe, expect, it } from "vitest";
import { API_URL } from "./config";

// TST-13: the suite must run on a fresh clone. The test API URL comes from
// vite.config.js `test.env`, a tracked file, not from a gitignored .env.test.
// If that entry is removed, a local .env.test would still let every other test
// pass here while a fresh clone fails; this pin catches it either way.
describe("test environment", () => {
  it("takes VITE_API_URL from the tracked vitest config", () => {
    expect(API_URL).toBe("http://api.test.invalid");
  });
});
