// B1: one modal box for the new workspace: focus goes in, stays in, and returns to the button that opened it. Escape closes it.
import { useEffect, useId, useRef, type ReactNode } from "react";
import { createPortal } from "react-dom";

export function FrameDialog({ title, onCancel, children, ...data }: { title: string; onCancel: () => void; children: ReactNode } & Record<`data-${string}`, string>) {
  const box = useRef<HTMLDivElement>(null);
  const id = useId();
  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    (box.current?.querySelector<HTMLElement>("textarea") ?? box.current)?.focus();
    return () => { if (opener && document.contains(opener)) opener.focus(); };
  }, []);
  const keys = (event: React.KeyboardEvent) => {
    if (event.key === "Escape") { event.stopPropagation(); onCancel(); return; }
    if (event.key !== "Tab") return;
    const stops = Array.from(box.current?.querySelectorAll<HTMLElement>("button:not(:disabled), textarea, select:not(:disabled), input:not(:disabled), [tabindex='0']") ?? []);
    const a = stops[0], b = stops[stops.length - 1];
    if (event.shiftKey && document.activeElement === a) { event.preventDefault(); b?.focus(); }
    else if (!event.shiftKey && document.activeElement === b) { event.preventDefault(); a?.focus(); }
  };
  // Drawn at the end of the workspace, so its title does not cut into the headings of the page.
  return createPortal(<div className="wsf-backdrop" onKeyDown={keys}>
    <div ref={box} className="wsf-dialog" role="dialog" aria-modal="true" aria-labelledby={id} tabIndex={-1} {...data}>
      <h2 id={id}>{title}</h2>
      {children}
    </div></div>, document.querySelector(".wsf") ?? document.body);
}
