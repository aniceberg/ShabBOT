import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useDraft } from "../useDraft";
import { callWS } from "../hass";
import { errorMessage, invalidateAll, useConfig } from "../api";
import { Check, Field, Loading, SaveBar } from "../components/ui";
import { EntityMultiPicker } from "../components/inputs";
import { dateShort, dayTime, time } from "../format";
import { VoicesEditor } from "./OmerPage";
import { PronunciationCard } from "./PronunciationCard";
import type { ReminderGroup, ReminderKind, RemindersConfig, UpcomingReminder } from "../types";

type MarkGroup = "candle" | "shkia" | "next_meal";
interface GroupInfo {
  id: ReminderGroup;
  label: string;
  hint: string;
  marks?: MarkGroup;
  wordings: { kind: ReminderKind; label: string }[];
}

const GROUPS: GroupInfo[] = [
  { id: "candle", label: "Candle-lighting countdown", marks: "candle",
    hint: "Before candle lighting on erev Shabbat and erev Yom Tov.",
    wordings: [{ kind: "candle", label: "Wording" }] },
  { id: "candle_now", label: "At candle lighting", hint: "Once, at candle-lighting time.",
    wordings: [{ kind: "candle_now", label: "Wording" }] },
  { id: "shkia", label: "Shkia countdown", marks: "shkia",
    hint: "Only the marks that fall after candle lighting are said.",
    wordings: [{ kind: "shkia", label: "Wording" }] },
  { id: "shkia_final", label: "Stop-melacha warning", hint: "Just before shkia.",
    wordings: [{ kind: "shkia_final", label: "Wording" }] },
  { id: "motzei", label: "Motzei Shabbat and Yom Tov", hint: "When melacha is permitted again, at the end of the whole Shabbat or Yom Tov.",
    wordings: [{ kind: "motzei", label: "Wording" }] },
  { id: "next_meal", label: "Next-meal preparation", marks: "next_meal",
    hint: "On a second Yom Tov night that isn't Shabbat, counting down to when you may start getting the next meal ready.",
    wordings: [{ kind: "next_meal", label: "Countdown wording" }, { kind: "next_meal_now", label: "When you may start" }] },
];
const KIND_LABEL: Record<ReminderKind, string> = {
  candle: "Candle countdown", candle_now: "Candle lighting", shkia: "Shkia countdown",
  shkia_final: "Stop melacha", motzei: "Motzei", next_meal: "Next-meal countdown", next_meal_now: "Next meal",
};
const DEFAULT_MARKS = [60, 30, 15, 5];

export function RemindersPage() {
  const { data } = useConfig();
  const [draft, setDraft, dirty, reset] = useDraft<RemindersConfig>(data?.config.reminders);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [testNote, setTestNote] = useState("");
  const dryRun = Boolean(data?.config.settings.dry_run);

  const draftKey = JSON.stringify(draft ?? null);
  const upcoming = useQuery({
    queryKey: ["reminders-upcoming", draftKey],
    queryFn: () => callWS<{ reminders: UpcomingReminder[] }>({
      type: "shabbot/reminders/upcoming", ...(draft ? { reminders: draft } : {}),
    }).then((r) => r.reminders),
    enabled: Boolean(draft),
    placeholderData: (prev) => prev,
    retry: 0,
  });

  if (!data || !draft) return <Loading />;
  const defaults = data.meta.reminder_templates;
  const set = <K extends keyof RemindersConfig>(k: K, v: RemindersConfig[K]) => setDraft({ ...draft, [k]: v });
  const groupOn = (g: ReminderGroup) => draft.groups[g] ?? true;
  const wording = (k: ReminderKind) => draft.templates[k] ?? defaults[k];
  const setWording = (k: ReminderKind, v: string | null) => {
    const next = { ...draft.templates };
    if (v === null) delete next[k];
    else next[k] = v;
    set("templates", next);
  };
  const list = upcoming.data ?? [];
  const canSpeak = draft.players.length > 0 && draft.voices.some((v) => v.engine_id);

  const save = async () => {
    setSaving(true);
    setError("");
    try {
      setDraft(await callWS<RemindersConfig>({ type: "shabbot/reminders/save", reminders: draft }));
      invalidateAll();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setSaving(false);
    }
  };
  const test = async (text: string) => {
    setTestNote("");
    try {
      await callWS({ type: "shabbot/reminders/test", text, reminders: draft });
      setTestNote(`Playing “${text}” now. See Activity if nothing is heard.`);
    } catch (e) {
      setTestNote(`Test failed: ${errorMessage(e)}`);
    }
  };

  return (
    <div className="sb-stack">
      <div className="sb-card sb-card-pad sb-stack">
        <div>
          <h3 className="sb-section-title">Spoken reminders</h3>
          <p className="sb-hint">
            Before and after Shabbat and Yom Tov, ShabBOT says a short reminder on your speakers: how long until candle
            lighting and shkia, when to stop melacha, and when it's permitted again. The times are the same ones your
            device schedules use, including early Shabbat.
          </p>
        </div>
        <Check checked={draft.enabled} onChange={(v) => set("enabled", v)}>Speak reminders</Check>
        {draft.enabled && dryRun && (
          <div className="sb-banner">Dry run is on: reminders are only written to Activity until you go live.</div>
        )}
        {draft.enabled && !dirty && list[0] && (
          <p className="sb-hint">Next: {dayTime(list[0].at)}, “{list[0].text}”</p>
        )}
      </div>

      <div className="sb-card sb-card-pad sb-stack">
        <div>
          <h3 className="sb-section-title">What to say</h3>
          <p className="sb-hint">
            In the wording, <code>{"{about}"}</code> is a rounded length (“about twenty minutes”) and{" "}
            <code>{"{About}"}</code> the same with a capital letter, <code>{"{time}"}</code> is the clock time (“at 6:08”,
            “a little after six”), <code>{"{minutes}"}</code> the exact number, and <code>{"{occasion}"}</code> Shabbat or
            the Yom Tov. Leave a wording blank to not say it.
          </p>
        </div>
        {GROUPS.map((g) => (
          <div key={g.id} className="sb-stack" style={{ gap: 8, paddingTop: 8, borderTop: "1px solid var(--divider, rgba(0,0,0,.08))" }}>
            <Check checked={groupOn(g.id)} onChange={(v) => set("groups", { ...draft.groups, [g.id]: v })}>
              <b>{g.label}</b>
            </Check>
            <small className="sb-hint">{g.hint}</small>
            {groupOn(g.id) && (
              <>
                {g.marks && (
                  <Field label="Minutes before" hint="Separate with commas, e.g. 60, 30, 15, 5.">
                    <MarksInput value={draft.marks[g.marks] ?? DEFAULT_MARKS}
                      onChange={(v) => set("marks", { ...draft.marks, [g.marks!]: v })} />
                  </Field>
                )}
                {g.id === "shkia_final" && (
                  <Field label="Minutes before shkia">
                    <input className="sb-input" type="number" min={1} max={180} style={{ maxWidth: 120 }}
                      value={draft.final_min} onChange={(e) => set("final_min", Number(e.target.value))} />
                  </Field>
                )}
                {g.wordings.map((w) => (
                  <Field key={w.kind} label={w.label}>
                    <div className="sb-row" style={{ flexWrap: "nowrap" }}>
                      <input className="sb-input" value={wording(w.kind)} onChange={(e) => setWording(w.kind, e.target.value)} />
                      {draft.templates[w.kind] !== undefined && draft.templates[w.kind] !== defaults[w.kind] && (
                        <button className="sb-btn sb-btn-sm" onClick={() => setWording(w.kind, null)}>Reset</button>
                      )}
                    </div>
                  </Field>
                ))}
              </>
            )}
          </div>
        ))}
      </div>

      <div className="sb-card sb-card-pad sb-stack">
        <h3 className="sb-section-title">Where and how</h3>
        <Field label="Speakers" hint="Media players, speakers or speaker groups. All of them play the reminder together. Alexa speakers use Alexa's own English voice.">
          <EntityMultiPicker value={draft.players} onChange={(v) => set("players", v)} domains={["media_player"]} />
        </Field>
        <VoicesEditor voices={draft.voices} lang="en" onChange={(v) => set("voices", v)} />
        <div className="sb-grid-2">
          <Field label="Volume (%)" hint="Set on the speakers before speaking. Blank = leave as is.">
            <input className="sb-input" type="number" min={0} max={100} value={draft.volume ?? ""}
              onChange={(e) => set("volume", e.target.value === "" ? null : Number(e.target.value))} />
          </Field>
          <Field label="Start early (seconds)" hint="Speakers like Sonos take a few seconds to start; this makes the words land on time.">
            <input className="sb-input" type="number" min={0} max={300} value={draft.lead_s}
              onChange={(e) => set("lead_s", Number(e.target.value))} />
          </Field>
          {draft.voices.length > 1 && (
            <Field label="Pause between voices (seconds)" hint="Long enough for the first voice to finish.">
              <input className="sb-input" type="number" min={0} max={120} value={draft.pause_s}
                onChange={(e) => set("pause_s", Number(e.target.value))} />
            </Field>
          )}
        </div>
        <div className="sb-row">
          <button className="sb-btn" disabled={!canSpeak} onClick={() => test(list[0]?.text ?? wording("candle_now"))}>
            Play the next reminder now
          </button>
          {testNote && <span className="sb-hint">{testNote}</span>}
        </div>
      </div>

      <SaveBar dirty={dirty} saving={saving} error={error} onSave={save} onReset={reset} />

      <PronunciationCard speakWith={draft} />

      <div className="sb-card sb-stack" style={{ gap: 0 }}>
        <div className="sb-card-pad" style={{ paddingBottom: 0 }}>
          <h3 className="sb-section-title">Coming up</h3>
          <p className="sb-hint">Everything that will be said in the next ten days{dirty ? ", with your unsaved changes" : ""}.</p>
        </div>
        {upcoming.isError && <p className="sb-error sb-card-pad">{errorMessage(upcoming.error)}</p>}
        {!upcoming.isError && list.length === 0 && <p className="sb-hint sb-card-pad">Nothing in the next ten days.</p>}
        {list.length > 0 && (
          <div className="sb-scroll-x">
            <table className="sb-table">
              <thead><tr><th>Day</th><th>Time</th><th>Reminder</th><th>Says</th><th></th></tr></thead>
              <tbody>
                {list.map((r) => (
                  <tr key={`${r.kind}-${r.at}`}>
                    <td>{dateShort(r.at)}</td>
                    <td>{time(r.at)}</td>
                    <td>{KIND_LABEL[r.kind]}</td>
                    <td>{r.text}</td>
                    <td><button className="sb-btn sb-btn-sm" disabled={!canSpeak} onClick={() => test(r.text)}>Play</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}

/** Comma-separated minutes, parsed when the field loses focus so typing isn't interrupted. */
function MarksInput({ value, onChange }: { value: number[]; onChange: (v: number[]) => void }) {
  const [text, setText] = useState(value.join(", "));
  useEffect(() => setText(value.join(", ")), [value.join()]);
  const commit = () => {
    const nums = [...new Set(text.split(/[\s,]+/).filter(Boolean).map(Number).filter((n) => Number.isInteger(n) && n >= 1 && n <= 720))]
      .sort((a, b) => b - a);
    onChange(nums);
    setText(nums.join(", "));
  };
  return <input className="sb-input" style={{ maxWidth: 240 }} value={text} onChange={(e) => setText(e.target.value)} onBlur={commit} />;
}
