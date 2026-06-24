import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { api } from "./api/client";

// A text input with a live suggestion dropdown of matching concept names.
export default function Autocomplete({
  value,
  onChange,
  onPick,
  placeholder,
  onEnter,
}: {
  value: string;
  onChange: (v: string) => void;
  onPick: (name: string) => void; // a suggestion was chosen
  placeholder?: string;
  onEnter?: () => void; // Enter pressed with no suggestion highlighted
}) {
  const [suggestions, setSuggestions] = useState<string[]>([]);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const boxRef = useRef<HTMLDivElement>(null);

  // Debounced lookup as the user types.
  useEffect(() => {
    const q = value.trim();
    if (!q) {
      setSuggestions([]);
      return;
    }
    const handle = setTimeout(async () => {
      const { data, error } = await api.GET("/explore/search", { params: { query: { q } } });
      if (!error) {
        setSuggestions(data.matches);
        setActive(-1);
      }
    }, 180);
    return () => clearTimeout(handle);
  }, [value]);

  // Close the dropdown when clicking elsewhere.
  useEffect(() => {
    const onDocMouseDown = (e: MouseEvent) => {
      if (boxRef.current && !boxRef.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onDocMouseDown);
    return () => document.removeEventListener("mousedown", onDocMouseDown);
  }, []);

  function pick(name: string) {
    onChange(name);
    setOpen(false);
    setSuggestions([]);
    onPick(name);
  }

  function onKeyDown(e: KeyboardEvent<HTMLInputElement>) {
    if (!open || suggestions.length === 0) {
      if (e.key === "Enter") {
        onEnter?.();
        setOpen(false); // also closes if a late fetch resolves after submit
      }
      return;
    }
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActive((a) => Math.min(a + 1, suggestions.length - 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActive((a) => Math.max(a - 1, 0));
    } else if (e.key === "Enter") {
      e.preventDefault();
      if (active >= 0) {
        pick(suggestions[active]);
      } else {
        // Submitting the typed term: collapse the dropdown so it's clear
        // something happened (the result lands on the canvas).
        onEnter?.();
        setOpen(false);
      }
    } else if (e.key === "Escape") {
      setOpen(false);
    }
  }

  return (
    <div className="ac" ref={boxRef}>
      <input
        value={value}
        placeholder={placeholder}
        onChange={(e) => {
          onChange(e.target.value);
          setOpen(true);
        }}
        onFocus={() => value.trim() && setOpen(true)}
        // Delay so a suggestion's mousedown/pick completes before closing.
        onBlur={() => setTimeout(() => setOpen(false), 120)}
        onKeyDown={onKeyDown}
      />
      {open && suggestions.length > 0 && (
        <ul className="ac-list">
          {suggestions.map((s, i) => (
            <li
              key={s}
              className={i === active ? "active" : ""}
              // mousedown (not click) fires before the input blurs
              onMouseDown={(e) => {
                e.preventDefault();
                pick(s);
              }}
              onMouseEnter={() => setActive(i)}
            >
              {s}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
