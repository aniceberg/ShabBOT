import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useDraft } from "../useDraft";
import { callWS } from "../hass";
import { errorMessage, invalidateAll, useConfig } from "../api";
import { Field, Icon, SaveBar } from "../components/ui";
import type { RemindersConfig } from "../types";

type Row = [string, string];

/** Words an English voice (and Alexa) should say differently, over ShabBOT's built-in list. */
export function PronunciationCard({ speakWith }: { speakWith: RemindersConfig }) {
  const { data } = useConfig();
  const saved = data?.config.pronunciations;
  const source = useMemo<Row[] | undefined>(() => (saved ? Object.entries(saved) : undefined), [saved]);
  const [rows, setRows, dirty, reset] = useDraft<Row[]>(source);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [sample, setSample] = useState("It's motzei Shabbat. Melacha is permitted.");
  const [note, setNote] = useState("");

  const draftRows = useMemo(() => Object.fromEntries((rows ?? []).filter(([w, s]) => w.trim() && s.trim())), [rows]);
  const preview = useQuery({
    queryKey: ["pronounce-preview", sample, JSON.stringify(draftRows)],
    queryFn: () => callWS<{ spoken: string }>({ type: "shabbot/pronunciations/preview", text: sample, rows: draftRows })
      .then((r) => r.spoken),
    enabled: Boolean(sample.trim()),
    placeholderData: (prev) => prev,
    retry: 0,
  });
  if (!data || !rows) return null;
  const builtIn = data.meta.default_pronunciations;
  const canSpeak = speakWith.players.length > 0 && (speakWith.voices.some((v) => v.engine_id));

  const update = (i: number, row: Row) => setRows(rows.map((r, j) => (j === i ? row : r)));
  const save = async () => {
    setSaving(true);
    setError("");
    try {
      await callWS({ type: "shabbot/pronunciations/save", rows: draftRows });
      invalidateAll();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setSaving(false);
    }
  };
  const speak = async () => {
    setNote("");
    try {
      await callWS({ type: "shabbot/reminders/test", text: sample, reminders: speakWith });
      setNote("Playing now on the reminder speakers.");
    } catch (e) {
      setNote(`Couldn't play it: ${errorMessage(e)}`);
    }
  };

  return (
    <div className="sb-card sb-card-pad sb-stack">
      <div>
        <h3 className="sb-section-title">Pronunciation</h3>
        <p className="sb-hint">
          An English voice spells out Hebrew words it doesn't know. Before a reminder or the Omer is sent to an English
          voice or to Alexa, ShabBOT respells these words so they sound right. Hebrew voices get the text as written.
          Add a word to change how it's said; spell a word as itself to have it read as written.
        </p>
      </div>
      {rows.length > 0 && (
        <div className="sb-stack" style={{ gap: 6 }}>
          {rows.map(([word, says], i) => (
            <div key={i} className="sb-row" style={{ flexWrap: "nowrap" }}>
              <input className="sb-input" placeholder="Word or phrase" value={word} onChange={(e) => update(i, [e.target.value, says])} />
              <span aria-hidden="true">→</span>
              <input className="sb-input" placeholder="Say it as" value={says}
                onChange={(e) => update(i, [word, e.target.value])} />
              <button className="sb-btn sb-btn-ghost sb-icon-btn sb-btn-danger" aria-label={`Remove ${word}`}
                onClick={() => setRows(rows.filter((_, j) => j !== i))}><Icon name="trash" size={16} /></button>
            </div>
          ))}
        </div>
      )}
      <div>
        <button className="sb-btn sb-btn-sm" onClick={() => setRows([...rows, ["", ""]])}><Icon name="plus" size={14} /> Add a word</button>
      </div>
      <details>
        <summary className="sb-hint" style={{ cursor: "pointer" }}>Built-in spellings ({Object.keys(builtIn).length})</summary>
        <table className="sb-table" style={{ marginTop: 8 }}>
          <tbody>
            {Object.entries(builtIn).map(([word, says]) => (
              <tr key={word}>
                <td>{word}</td>
                <td>{draftRows[word] ? <s>{says}</s> : says}{draftRows[word] ? ` → ${draftRows[word]}` : ""}</td>
                <td>
                  {!draftRows[word] && (
                    <button className="sb-btn sb-btn-sm" onClick={() => setRows([...rows, [word, says]])}>Change</button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
      <Field label="Try it" hint="What an English voice will be sent, with your changes.">
        <input className="sb-input" value={sample} onChange={(e) => setSample(e.target.value)} />
      </Field>
      {preview.data && <div className="sb-card sb-card-pad">{preview.data}</div>}
      <div className="sb-row">
        <button className="sb-btn" disabled={!canSpeak || dirty || !sample.trim()} onClick={speak}>Speak it</button>
        <span className="sb-hint">{dirty ? "Save to hear your changes." : note}</span>
      </div>
      <SaveBar dirty={dirty} saving={saving} error={error} onSave={save} onReset={reset} />
    </div>
  );
}
