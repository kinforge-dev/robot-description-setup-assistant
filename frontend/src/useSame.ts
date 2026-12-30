import { useState } from "react";

/**
 * The value of the last render while it says the same, by its JSON. An effect that depends on
 * it runs again when its content changes, not when only a new object of the same comes in.
 */
export function useSame<T>(value: T): T {
  const [kept, setKept] = useState(value);
  const changed = JSON.stringify(kept) !== JSON.stringify(value);
  if (changed) setKept(value); // React renders again at once, before anything is shown
  return changed ? value : kept;
}
