import { useId, useLayoutEffect, useRef, useState } from "react";
import { t } from "../i18n";

interface RangeFilterProps {
  label: string;
  from: string;
  to: string;
  min: number;
  max: number;
  step: number;
  unit?: string;
  onChange: (from: string, to: string) => void;
}

export default function RangeFilter({ label, from, to, min, max, step, unit, onChange }: RangeFilterProps) {
  const [open, setOpen] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLFormElement>(null);
  const id = useId();
  const summary = from && to ? `${from}–${to}` : from ? `≥ ${from}` : to ? `≤ ${to}` : "—";

  useLayoutEffect(() => {
    if (!open) return;
    const popup = panel.current!;
    const anchor = button.current!;
    function position() {
      const rect = anchor.getBoundingClientRect();
      const left = Math.max(8, Math.min(rect.left, document.documentElement.clientWidth - popup.offsetWidth - 8));
      popup.style.left = `${left - rect.left}px`;
      popup.classList.toggle("above", rect.bottom + popup.offsetHeight + 8 > window.innerHeight && rect.top > popup.offsetHeight + 8);
    }
    function dismiss(event: Event) {
      if (!anchor.parentElement?.contains(event.target as Node)) setOpen(false);
    }
    position();
    popup.querySelector("input")?.focus();
    window.addEventListener("resize", position);
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("focusin", dismiss);
    return () => {
      window.removeEventListener("resize", position);
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("focusin", dismiss);
    };
  }, [open]);

  function close() {
    setOpen(false);
    button.current?.focus();
  }

  return (
    <div className="range-filter" onKeyDown={(event) => {
      if (open && event.key === "Escape") {
        event.stopPropagation();
        close();
      }
    }}>
      <button type="button" className="range-trigger" ref={button} aria-expanded={open}
        aria-haspopup="dialog" aria-controls={open ? id : undefined} onClick={() => setOpen(!open)}>
        <span>{label}</span>
        {summary}{unit && (from || to) ? ` ${unit}` : ""}
      </button>
      {open && (
        <form id={id} role="dialog" aria-label={label} ref={panel} className="range-popup"
          onSubmit={(event) => { event.preventDefault(); close(); }}
          onChange={(event) => {
            const form = event.currentTarget;
            const low = form.elements.namedItem("from") as HTMLInputElement;
            const high = form.elements.namedItem("to") as HTMLInputElement;
            high.setCustomValidity(low.valueAsNumber > high.valueAsNumber ? t("Bis darf nicht kleiner als Von sein.") : "");
            if (form.checkValidity()) onChange(low.value, high.value);
          }}>
          <label>{t("Von")}{unit && ` (${unit})`}
            <input name="from" type="number" min={min} max={max} step={step} defaultValue={from} />
          </label>
          <label>{t("Bis")}{unit && ` (${unit})`}
            <input name="to" type="number" min={min} max={max} step={step} defaultValue={to} />
          </label>
          <div className="range-actions">
            <button type="button" onClick={() => { onChange("", ""); close(); }}>{t("Leeren")}</button>
            <button type="submit" className="primary">{t("Fertig")}</button>
          </div>
        </form>
      )}
    </div>
  );
}
