import type { ReactNode } from "react";
import { ReadFailure } from "@/components/ReadFailure";
import { ReadError } from "./public-read";

export function withPublicRead<Args extends unknown[]>(page: (...args: Args) => Promise<ReactNode>) {
  return async function PublicPage(...args: Args) {
    try {
      return await page(...args);
    } catch (error) {
      // Preserve redirects, confirmed 404s and programming errors.
      if (!(error instanceof ReadError) || error.kind === "missing") throw error;
      return <ReadFailure timeout={error.kind === "timeout"} />;
    }
  };
}

// Metadata must not prevent the page itself from rendering the recovery action.
export async function forMetadata<T>(request: Promise<T>) {
  try {
    return await request;
  } catch (error) {
    if (error instanceof ReadError) return null;
    throw error;
  }
}
