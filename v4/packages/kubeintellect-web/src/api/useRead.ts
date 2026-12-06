import { useQuery } from "@tanstack/react-query";

import type { Read } from "../lib/now";
import { ApiError } from "./client";

export const errorText = (error: unknown) => (error instanceof ApiError ? error.detail : "No answer from the server.");

/** A query as what it is: data (maybe old), when it was read, and why the last read failed. */
export function useRead<T>(queryKey: readonly unknown[], read: (signal: AbortSignal) => Promise<T>, every?: number): Read<T> {
  const query = useQuery({ queryKey, queryFn: ({ signal }) => read(signal), refetchInterval: every });
  return {
    data: query.data,
    readAt: query.dataUpdatedAt || undefined,
    error: query.error ? errorText(query.error) : undefined,
  };
}
