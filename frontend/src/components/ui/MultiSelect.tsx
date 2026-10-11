"use client";

import { useEffect, useRef, useState } from "react";
import { Check, ChevronDown } from "lucide-react";

export interface MultiSelectOption {
  value: string;
  label: string;
}

interface MultiSelectProps {
  label: string;
  options: MultiSelectOption[];
  /** Selected values. Empty means "no restriction" and reads as `allLabel`. */
  value: string[];
  onChange: (next: string[]) => void;
  allLabel?: string;
  className?: string;
}

/** Compact checkbox dropdown for filters (e.g. languages). */
export function MultiSelect({
  label,
  options,
  value,
  onChange,
  allLabel = "All",
  className = "",
}: MultiSelectProps) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    function onDown(e: MouseEvent) {
      if (!rootRef.current?.contains(e.target as Node)) setOpen(false);
    }
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") setOpen(false);
    }
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const everything = value.length === 0 || value.length === options.length;
  const summary = everything
    ? allLabel
    : options
        .filter((o) => value.includes(o.value))
        .map((o) => o.label)
        .join(", ");

  function toggle(v: string) {
    onChange(value.includes(v) ? value.filter((x) => x !== v) : [...value, v]);
  }

  return (
    <div ref={rootRef} className={`relative ${className}`}>
      <button
        type="button"
        aria-label={label}
        aria-haspopup="listbox"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
        className="flex h-9 min-w-[9.5rem] cursor-pointer items-center justify-between gap-2 rounded-v-lg border border-v-line-strong bg-white px-3.5 text-xs text-v-fg transition-colors hover:border-v-accent focus:border-v-accent focus:outline-none"
      >
        <span className="truncate">{summary}</span>
        <ChevronDown className="size-3.5 shrink-0 text-v-muted" strokeWidth={2} />
      </button>
      {open ? (
        <div
          role="listbox"
          aria-multiselectable="true"
          className="absolute left-0 top-full z-40 mt-1.5 min-w-full overflow-hidden rounded-v-md border border-v-line bg-white p-1 shadow-xl"
        >
          {options.map((o) => {
            const checked = value.includes(o.value);
            return (
              <button
                key={o.value}
                type="button"
                role="option"
                aria-selected={checked}
                onClick={() => toggle(o.value)}
                className="flex w-full cursor-pointer items-center gap-2.5 rounded-v-sm px-2.5 py-2 text-left text-xs text-v-fg transition-colors hover:bg-v-soft"
              >
                <span
                  className={`flex size-4 shrink-0 items-center justify-center rounded-[4px] border ${
                    checked ? "border-v-accent bg-v-accent text-white" : "border-v-line-strong bg-white"
                  }`}
                >
                  {checked ? <Check className="size-3" strokeWidth={3} /> : null}
                </span>
                {o.label}
              </button>
            );
          })}
        </div>
      ) : null}
    </div>
  );
}
