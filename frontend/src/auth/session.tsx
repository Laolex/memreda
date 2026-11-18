import { useSyncExternalStore } from "react";

import { getToken, subscribeToken } from "./token";

/** The current development token, or null when signed out. Re-renders on change. */
export function useToken(): string | null {
  return useSyncExternalStore(subscribeToken, getToken, () => null);
}
