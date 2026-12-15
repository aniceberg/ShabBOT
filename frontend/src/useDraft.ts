import { useEffect, useRef, useState } from "react";

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

/**
 * Local editable copy of server data. If the server copy changes (e.g. from Home Assistant or another
 * browser) while there are no unsaved edits, the draft follows it; unsaved edits are never overwritten.
 */
export function useDraft<T>(source: T | undefined): [T | undefined, (v: T) => void, boolean, () => void] {
  const [draft, setDraft] = useState<T | undefined>(source === undefined ? undefined : structuredClone(source));
  const base = useRef<T | undefined>(source);
  useEffect(() => {
    if (source === undefined) return;
    // Compare with the copy the draft was made from. React runs the updater later, after base.current
    // already points at the new source, so it must not read base.current itself.
    const previous = base.current;
    setDraft((d) => (d === undefined || same(d, previous) ? structuredClone(source) : d));
    base.current = source;
  }, [source]);
  const dirty = draft !== undefined && source !== undefined && !same(draft, source);
  const reset = () => source !== undefined && setDraft(structuredClone(source));
  return [draft, setDraft as (v: T) => void, dirty, reset];
}
