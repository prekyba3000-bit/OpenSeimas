import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createQueryClient } from "../lib/createQueryClient";
import { ApiError, api, request, resetApiWarmth } from "./api";

// Evaluation PERF-08: request() retried up to 3 times, inside React Query's 3
// attempts, so one failing query became up to 9 HTTP requests and a burst fed
// on itself. One layer now, jittered, and the server's Retry-After is honoured.

function problem(status: number, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify({ detail: "busy" }), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

function ok(body: unknown = { ok: true }) {
  return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
}

async function warmUp() {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(ok()));
  await request("/warm");
}

describe("one retry layer under load", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    resetApiWarmth();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("a failing query sends at most request()'s attempts, not attempts squared", async () => {
    await warmUp();
    const fetchMock = vi.fn().mockImplementation(() => Promise.resolve(problem(503)));
    vi.stubGlobal("fetch", fetchMock);

    const client = createQueryClient();
    await expect(
      client.fetchQuery({ queryKey: ["burst"], queryFn: () => api.getMpProfile("x") }),
    ).rejects.toBeInstanceOf(ApiError);

    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("does not retry 429: the server asked the client to slow down", async () => {
    const fetchMock = vi.fn().mockResolvedValue(problem(429));
    vi.stubGlobal("fetch", fetchMock);

    await expect(request("/x", { retries: 2, retryDelayMs: 1 })).rejects.toBeInstanceOf(ApiError);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("waits at least the server's Retry-After before retrying", async () => {
    vi.useFakeTimers();
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(problem(503, { "Retry-After": "2" }))
      .mockResolvedValueOnce(ok());
    vi.stubGlobal("fetch", fetchMock);

    const pending = request("/x", { retries: 1, retryDelayMs: 1 });
    await vi.advanceTimersByTimeAsync(1999);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(10);
    await pending;
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("does not wait out an unreasonable Retry-After", async () => {
    vi.useFakeTimers();
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(problem(503, { "Retry-After": "3600" }))
      .mockResolvedValueOnce(ok());
    vi.stubGlobal("fetch", fetchMock);

    const pending = request("/x", { retries: 1, retryDelayMs: 1 });
    await vi.advanceTimersByTimeAsync(5001);
    await pending;
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("spreads retries so readers who failed together do not retry together", async () => {
    vi.useFakeTimers();
    const random = vi.spyOn(Math, "random");
    const delays: number[] = [];
    for (const r of [0, 0.999]) {
      random.mockReturnValue(r);
      const fetchMock = vi.fn().mockResolvedValueOnce(problem(503)).mockResolvedValueOnce(ok());
      vi.stubGlobal("fetch", fetchMock);
      const pending = request("/x", { retries: 1, retryDelayMs: 1000 });
      let waited = 0;
      while (fetchMock.mock.calls.length < 2) {
        await vi.advanceTimersByTimeAsync(50);
        waited += 50;
      }
      await pending;
      delays.push(waited);
    }
    expect(delays[1] - delays[0]).toBeGreaterThanOrEqual(900);
  });
});
