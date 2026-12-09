import { QueryClient } from "@tanstack/react-query";

export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 5 * 60 * 1000,
        gcTime: 30 * 60 * 1000,
        // One retry layer, and it is api.request()'s: it knows which statuses
        // are worth retrying, honours Retry-After, and while the backend is cold
        // deliberately makes one long attempt. React Query used to retry the
        // whole request twice more on top, so one failing query became up to
        // nine HTTP requests and a burst fed on itself (evaluation PERF-08).
        // After a failure the reader's own retry button refetches.
        retry: false,
        // networkMode stays the default "online": offline, a query pauses
        // (fetchStatus "paused") instead of erroring. The views read that paused
        // state as the offline signal and show the connection screen — see
        // isConnectionProblem in ConnectionState. This tracks real device
        // connectivity rather than firing a request we know will fail.
      },
    },
  });
}
