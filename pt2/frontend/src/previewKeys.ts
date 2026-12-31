import { useEffect, useRef, useState } from "react";

export const shortcutHint = "← / → Previous or next · Space Favorite · 1–5 Stars · 0 Clear stars";

export function usePreviewKeys(active: boolean, busy: boolean, error: string, apply: (key: string) => void,
  onDelete?: () => void, extra: string[] = []) {
  const previousError = useRef(error);
  const [keys, setKeys] = useState<string[]>([]);
  useEffect(() => {
    if (!active) {
      setKeys(previous => previous.length ? [] : previous);
      return;
    }
    function handle(event: KeyboardEvent) {
      if (event.defaultPrevented || event.isComposing || event.ctrlKey || event.altKey || event.metaKey || event.shiftKey) return;
      const target = event.target;
      if (target instanceof HTMLElement) {
        if (target.isContentEditable || target.closest("input, textarea, select, video, audio, dialog")) return;
        if (event.key === " " && target.closest("button, a, summary")) return;
      }
      if (event.key === "Delete" && onDelete) {
        event.preventDefault();
        if (!event.repeat && !busy && !keys.length) onDelete();
        return;
      }
      if (!["ArrowLeft", "ArrowRight", " ", "Delete", ...extra].includes(event.key) && !/^[0-5]$/.test(event.key)) return;
      event.preventDefault();
      if (!event.repeat) setKeys(previous => [...previous, event.key]);
    }
    window.addEventListener("keydown", handle);
    return () => window.removeEventListener("keydown", handle);
  }, [active, busy, keys.length, onDelete, extra.join()]);

  // Apply each keystroke against the acknowledged selection and metadata. A slow
  // save must not turn "next, five stars" into a rating on the previous photo.
  useEffect(() => {
    const failed = error && previousError.current !== error;
    previousError.current = error;
    if (failed) {
      setKeys([]);
      return;
    }
    if (!active || busy || !keys.length) return;
    setKeys(previous => previous.slice(1));
    apply(keys[0]);
  }, [active, busy, error, keys, apply]);
}
