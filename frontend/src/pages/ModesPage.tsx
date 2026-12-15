import { useState } from "react";
import { useDraft } from "../useDraft";
import { callWS } from "../hass";
import { errorMessage, invalidateAll, useConfig } from "../api";
import { Check, Field, Icon, Loading, SaveBar } from "../components/ui";
import { addDays, isoDate, plainDay } from "../format";
import type { Mode } from "../types";

type Kind = "pause" | "until" | "from" | "between";

const KINDS: { kind: Kind; label: string }[] = [
  { kind: "pause", label: "Pause" },
  { kind: "until", label: "Pause until…" },
  { kind: "from", label: "Pause from…" },
  { kind: "between", label: "Pause from… through…" },
];

const kindOf = (m: Mode): Kind => (m.start ? (m.end ? "between" : "from") : m.end ? "until" : "pause");

/** "Paused through Fri, Dec 18" and the like. */
export function pauseSummary(m: Mode): string {
  switch (kindOf(m)) {
    case "pause": return "Paused until you resume";
    case "until": return `Paused through ${plainDay(m.end!)}`;
    case "from": return `Paused from ${plainDay(m.start!)} until you resume`;
    default: return `Paused ${plainDay(m.start!)} through ${plainDay(m.end!)}`;
  }
}

const covers = (m: Mode, day: string) => m.enabled && (!m.start || m.start <= day) && (!m.end || day <= m.end);

export function ModesPage() {
  const { data } = useConfig();
  const [modes, setModes, dirty, reset] = useDraft<Mode[]>(data?.config.modes);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  if (!data || !modes) return <Loading />;

  const now = new Date();
  const today = isoDate(now);
  const inAWeek = isoDate(addDays(now, 7));
  const set = (i: number, patch: Partial<Mode>) => setModes(modes.map((m, j) => (j === i ? { ...m, ...patch } : m)));
  const setKind = (i: number, kind: Kind) => {
    const m = modes[i];
    const start = m.start ?? today;
    const end = m.end ?? (start > today ? isoDate(addDays(new Date(`${start}T12:00`), 7)) : inAWeek);
    set(i, {
      pause: { start: null, end: null },
      until: { start: null, end },
      from: { start, end: null },
      between: { start, end },
    }[kind]);
  };
  const persist = async (next: Mode[]) => {
    setSaving(true);
    setError("");
    try {
      setModes(await callWS<Mode[]>({ type: "shabbot/modes/save", modes: next }));
      invalidateAll();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setSaving(false);
    }
  };
  const saved = data.config.modes;
  const activeNow = saved.find((m) => covers(m, today));
  const resume = () => {
    if (!confirm("Resume ShabBOT now? It will put every device where it should be right away.")) return;
    // Turn off every pause covering today. A pause that started before today keeps its history as an end date.
    const yesterday = isoDate(addDays(now, -1));
    persist(saved.map((m) => {
      if (!covers(m, today)) return m;
      return m.start && m.start < today ? { ...m, end: yesterday } : { ...m, enabled: false };
    }));
  };

  return (
    <div className="sb-stack">
      <div className="sb-card sb-card-pad sb-stack">
        <h3 className="sb-section-title">Vacation mode</h3>
        <p className="sb-hint">
          While ShabBOT is paused it doesn't run routines or protect devices, and it doesn't play reminders or the Omer.
          When the pause ends, it puts every device where it should be at that moment. A pause starts at midnight on
          its first day and ends at midnight after its last day.
        </p>
        {activeNow && (
          <div className="sb-banner sb-banner-paused">
            <span><strong>{activeNow.name}:</strong> {pauseSummary(activeNow)}.</span>
            <span className="sb-spacer" />
            <button className="sb-btn sb-btn-sm" disabled={saving || dirty} onClick={resume}>Resume now</button>
          </div>
        )}
      </div>
      {modes.map((m, i) => {
        const kind = kindOf(m);
        const past = !!m.end && m.end < today;
        const status = !m.enabled ? null : covers(m, today) ? "Paused now" : past ? "Over" : "Scheduled";
        return (
          <div key={m.id || i} className="sb-card sb-card-pad sb-stack">
            <div className="sb-row">
              <input className="sb-input" style={{ maxWidth: 280, fontWeight: 600 }} value={m.name}
                aria-label="Name" onChange={(e) => set(i, { name: e.target.value })} />
              {status && <span className={`sb-badge ${status === "Paused now" ? "sb-badge-paused" : ""}`}>{status}</span>}
              <span className="sb-spacer" />
              <Check checked={m.enabled} onChange={(v) => set(i, { enabled: v })}>On</Check>
              <button className="sb-btn sb-btn-ghost sb-icon-btn sb-btn-danger" aria-label="Delete pause"
                onClick={() => setModes(modes.filter((_, j) => j !== i))}><Icon name="trash" size={16} /></button>
            </div>
            <div className="sb-row" role="radiogroup" aria-label="When">
              {KINDS.map((k) => (
                <button key={k.kind} role="radio" aria-checked={kind === k.kind}
                  className={`sb-btn sb-btn-sm ${kind === k.kind ? "sb-btn-primary" : ""}`}
                  onClick={() => setKind(i, k.kind)}>{k.label}</button>
              ))}
            </div>
            {kind !== "pause" && (
              <div className="sb-grid-2">
                {(kind === "from" || kind === "between") && (
                  <Field label="From">
                    <input className="sb-input" type="date" value={m.start ?? ""}
                      onChange={(e) => e.target.value && set(i, { start: e.target.value })} />
                  </Field>
                )}
                {(kind === "until" || kind === "between") && (
                  <Field label="Through" hint="The last day of the pause.">
                    <input className="sb-input" type="date" value={m.end ?? ""} min={m.start ?? undefined}
                      onChange={(e) => e.target.value && set(i, { end: e.target.value })} />
                  </Field>
                )}
              </div>
            )}
            <p className="sb-hint">{m.enabled ? pauseSummary(m) : "Off: this pause does nothing."}</p>
          </div>
        );
      })}
      <div className="sb-row">
        <button className="sb-btn" onClick={() => setModes([...modes, { id: "", name: "Vacation", enabled: true, start: null, end: inAWeek }])}>
          <Icon name="plus" size={16} /> Add a pause
        </button>
      </div>
      <SaveBar dirty={dirty} saving={saving} error={error} onSave={() => persist(modes)} onReset={reset} />
    </div>
  );
}
