import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api, ENRICH_FELD_LABELS, type EnrichField, type EnrichPreview } from "../api";
import { t, useLocale } from "../i18n";

const fields = Object.keys(ENRICH_FELD_LABELS) as EnrichField[];

export default function AdminEnrichPanel({ onEnriched }: { onEnriched: () => void }) {
  useLocale();
  const controller = useRef<AbortController | null>(null);
  const [searchParams, setSearchParams] = useSearchParams();
  const [preview, setPreview] = useState<EnrichPreview | null>(null);
  const [selected, setSelected] = useState<EnrichField[]>(fields);
  const [action, setAction] = useState<"selection" | "votes" | null>(null);
  const busy = action !== null;
  const [message, setMessage] = useState("");

  const imFilter = searchParams.has("fehlt");

  useEffect(() => {
    void api.enrichPreview().then(setPreview).catch((e: unknown) => setMessage(e instanceof Error ? e.message : t("Fehler")));
  }, []);

  // Auswahl folgt dem aktiven Filter
  useEffect(() => {
    const aktuell = searchParams.get("fehlt");
    if (aktuell === null) return;
    const gewuenscht = selected.join(",");
    if (aktuell === gewuenscht) return;
    const next = new URLSearchParams(searchParams);
    if (gewuenscht) next.set("fehlt", gewuenscht);
    else next.delete("fehlt");
    setSearchParams(next, { replace: true });
  }, [selected, searchParams, setSearchParams]);

  function toggle(field: EnrichField) {
    setSelected((current) => (current.includes(field) ? current.filter((x) => x !== field) : [...current, field]));
  }

  function toggleFilter(aktiv: boolean) {
    const next = new URLSearchParams(searchParams);
    if (aktiv) next.set("fehlt", selected.join(","));
    else next.delete("fehlt");
    setSearchParams(next, { replace: true });
  }

  async function run(mode: "selection" | "votes") {
    setAction(mode);
    setMessage("");
    try {
      if (mode === "votes") {
        const { updated, failed, offen } = await api.backfillVotes();
        if (updated > 0) onEnriched();
        setMessage(`${t("IMDb-Stimmen")} · ${t("Aktualisiert")}: ${updated} · ${t("Offen")}: ${offen} · ${t("Fehler")}: ${failed.length}`);
        return;
      }
      controller.current = new AbortController();
      await api.enrich(
        selected,
        (line) => {
          const x = line as { status?: string; ergänzt?: number; gesamt?: number; verarbeitet?: number; aktuell?: { titel?: string }; felder?: string[] };
          if (x.status === "progress") setMessage(`${x.verarbeitet ?? 0} / ${x.gesamt ?? 0}: ${x.aktuell?.titel ?? "Unbekannter Film"} – ${x.felder?.join(", ") ?? ""}`);
          if (x.status === "done") setMessage(`${t("Fertig")}: ${x.ergänzt ?? 0}`);
          if (x.status === "aborted") setMessage(`${t("Abgebrochen")} ${x.verarbeitet ?? 0} ${t("Filmen")}.`);
        },
        controller.current.signal
      );
      onEnriched();
      setPreview(await api.enrichPreview());
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") setMessage(t("Abbruch angefordert – der aktuelle Film wird noch beendet."));
      else setMessage(e instanceof Error ? e.message : t("Fehler"));
    } finally {
      controller.current = null;
      setAction(null);
    }
  }

  function cancel() {
    controller.current?.abort();
    setMessage(t("Abbruch angefordert – der aktuelle Film wird noch beendet."));
  }

  return (
    <section className="admin-panel">
      <h2>{t("Daten ergänzen")}</h2>
      <p>{t("Aktuelle Lücken:")}</p>
      {preview ? (
        <div className="enrich-stats">
          {fields.map((f) => (
            <label key={f}>
              <input type="checkbox" checked={selected.includes(f)} onChange={() => toggle(f)} disabled={busy} />
              {t(ENRICH_FELD_LABELS[f])}: {preview[f]}
            </label>
          ))}
        </div>
      ) : (
        <p>{t("Lade Statistik …")}</p>
      )}
      <label className="enrich-filter">
        <input type="checkbox" checked={imFilter} onChange={(e) => toggleFilter(e.target.checked)} />
        {t("Nur diese Filme in der Sammlung anzeigen")}
      </label>
      <button className="primary" onClick={() => void run("selection")} disabled={busy || !preview || selected.length === 0}>
        {action === "selection" ? t("Ergänze …") : t("Auswahl ergänzen")}
      </button>
      {action === "selection" && <button onClick={cancel}>{t("Abbrechen")}</button>}
      <button onClick={() => void run("votes")} disabled={busy}>
        {action === "votes" ? t("Ergänze IMDb-Stimmen …") : t("Nur fehlende IMDb-Stimmen ergänzen")}
      </button>
      {message && <p role="status">{message}</p>}
    </section>
  );
}
