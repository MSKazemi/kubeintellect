import { QueryClient } from "@tanstack/react-query";

export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        // A failed read is shown as failed at once; the screens that poll try again on their own.
        retry: false,
        // Offline must end in a failed read, not in a read silently put on hold.
        networkMode: "always",
      },
    },
  });
}
