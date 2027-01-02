import { useEffect, useState } from "react";
import { api, type ListSummary, type Movie, type PlayInfo } from "../api";
import { useAuth } from "../auth";
import { currentLocale, formatImdb, t, useLocale } from "../i18n";

const STATUS_OPTIONS: Array<["neu" | "schauen" | "gesehen" | "kein_interesse", string]> = [
  ["neu", "Neu"],
  ["schauen", "Schauen"],
  ["gesehen", "Gesehen"],
  ["kein_interesse", "Kein Interesse"],
];

function formatAddedAt(value: string): string {
  // SQLite-Datumsstring "YYYY-MM-DD HH:MM:SS" → "TT.MM.JJJJ, HH:MM" (Ortszeit)
  const d = new Date(value.replace(" ", "T") + "Z");
  if (Number.isNaN(d.getTime())) return value;
  return d.toLocaleString(currentLocale() === "de" ? "de-DE" : "en-GB", {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}
function formatNumber(value: number, fractionDigits = 0): string {
  return new Intl.NumberFormat(currentLocale() === "de" ? "de-DE" : "en-GB", {
    minimumFractionDigits: fractionDigits,
    maximumFractionDigits: fractionDigits,
  }).format(value);
}

function formatIsoDate(value: string | null): string {
  if (!value) return "";
  const [year, month, day] = value.split("-");
  return year && month && day ? `${day}.${month}.${year}` : value;
}

function parseEuropeanDate(value: string): string | null {
  const match = /^(\d{2})\.(\d{2})\.(\d{4})$/.exec(value.trim());
  if (!match) return null;
  const [, day, month, year] = match;
  const date = new Date(Date.UTC(Number(year), Number(month) - 1, Number(day)));
  if (
    date.getUTCDate() !== Number(day) ||
    date.getUTCMonth() !== Number(month) - 1 ||
    date.getUTCFullYear() !== Number(year)
  ) return null;
  return `${year}-${month}-${day}`;
}


export default function MovieDetailModal({
  movie,
  onClose,
  onChanged,
  onSelectActor,
  onSelectGenre,
  onSelectLand,
  onSelectRegisseur,
}: {
  movie: Movie;
  onClose: () => void;
  onChanged: () => void;
  onSelectActor?: (name: string) => void;
  onSelectGenre?: (genre: string) => void;
  onSelectLand?: (land: string) => void;
  onSelectRegisseur?: (name: string) => void;
}) {
  const canEdit = useAuth().user?.read_only !== 1;
  const [lists, setLists] = useState<ListSummary[]>([]);
  const [inLists, setInLists] = useState<Set<number>>(new Set(movie.my_list_ids));
  const [note, setNote] = useState(movie.my_note ?? "");
  const [statusDate, setStatusDate] = useState(formatIsoDate(movie.my_status_at ?? null));
  const [saved, setSaved] = useState("");
  const [savedIsError, setSavedIsError] = useState(false);
  const [showPictures, setShowPictures] = useState(false);
  const [enrichMsg, setEnrichMsg] = useState("");
  const [enrichBusy, setEnrichBusy] = useState(false);
  const [play, setPlay] = useState<PlayInfo | null>(null);
  const [ziel, setZiel] = useState("desktop");
  useLocale();
  const imdb = formatImdb(movie.imdb_bewertung, movie.imdb_stimmen);
  const [dateiIdx, setDateiIdx] = useState(0);

  useEffect(() => {
    let aktiv = true;
    api
      .playInfo(movie.tmdb_id)
      .then((info) => {
        if (!aktiv) return;
        setPlay(info);
        const vorhanden = info.dateien[0]?.ziele.map((z) => z.name) ?? [];
        const bevorzugt = /android/i.test(navigator.userAgent) ? "android" : "desktop";
        setZiel(vorhanden.includes(bevorzugt) ? bevorzugt : (vorhanden[0] ?? "desktop"));
      })
      .catch(() => {
        if (aktiv) setPlay(null);
      });
    return () => {
      aktiv = false;
    };
  }, [movie.tmdb_id]);

  function abspielen() {
    const datei = play?.dateien[dateiIdx];
    const url = datei?.ziele.find((z) => z.name === ziel)?.url;
    if (!url) return;
    // In der Hauptanwendung steckt diese Seite in einem iframe. Ein externes
    // Protokoll (dvbplay://, intent://) startet der Browser nicht aus einem
    // Unterrahmen - die Navigation muss aus dem obersten Fenster kommen. Sind
    // beide nicht gleicher Herkunft, wirft der Zugriff und der Klick bleibt im
    // Rahmen, wie vor dem Einbetten.
    try {
      const top = window.top;
      if (top && top !== window) {
        top.location.href = url;
        return;
      }
    } catch {
      // Fremde Herkunft: der oberste Rahmen ist nicht erreichbar.
    }
    window.location.href = url;
  }

  async function enrich() {
    setEnrichBusy(true);
    setEnrichMsg("");
    try {
      const r = await api.enrichFilm(movie.tmdb_id);
      setEnrichMsg(r.ergänzt.length ? `${t("Ergänzt")}: ${r.ergänzt.join(", ")}` : t("Keine Lücken gefunden."));
      onChanged();
    } catch (err) {
      setEnrichMsg(err instanceof Error ? `${t("Fehler")}: ${err.message}` : t("Fehler"));
    } finally {
      setEnrichBusy(false);
    }
  }

  useEffect(() => {
    api.lists().then(setLists).catch(() => {});
  }, []);

  useEffect(() => {
    setStatusDate(formatIsoDate(movie.my_status_at ?? null));
  }, [movie.tmdb_id, movie.my_status_at]);

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
        return;
      }
      const t = e.target as HTMLElement | null;
      if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA")) return;
      if (e.key.toLowerCase() === "p") setShowPictures((v) => !v);
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  async function change(action: () => Promise<void>, okText: string): Promise<boolean> {
    setSaved("");
    setSavedIsError(false);
    try {
      await action();
      setSaved(okText);
      onChanged();
      return true;
    } catch (err) {
      setSaved(err instanceof Error ? err.message : t("Fehler"));
      setSavedIsError(true);
      return false;
    }
  }

  async function saveStatusDate() {
    const iso = parseEuropeanDate(statusDate);
    if (!iso) {
      setSaved(t("Ungültiges Datum (TT.MM.JJJJ)."));
      setSavedIsError(true);
      return;
    }
    if (!movie.my_status) return;
    await change(
      () => api.setWatchStatus(movie.tmdb_id, movie.my_status ?? "gesehen", iso),
      t("Statusdatum gespeichert.")
    );
  }

  async function toggleList(listId: number) {
    const next = new Set(inLists);
    if (next.has(listId)) {
      next.delete(listId);
      if (await change(() => api.removeFromList(listId, movie.tmdb_id), t("Aus Liste entfernt."))) {
        setInLists(next);
      }
    } else {
      next.add(listId);
      if (await change(() => api.addToList(listId, movie.tmdb_id), t("Zur Liste hinzugefügt."))) {
        setInLists(next);
      }
    }
  }

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal movie-detail" onClick={(e) => e.stopPropagation()}>
        <h2>{movie.titel} {movie.jahr ? `(${movie.jahr})` : ""}</h2>
        <p className="genres">
          {t("Quelle:")} {movie.source === "kodi" ? t("Kodi") : `${t("Manuell hinzugefügt")}${movie.added_by_name ? ` – ${movie.added_by_name}` : ""}`}{movie.added_at ? `, ${formatAddedAt(movie.added_at)}` : ""}
        </p>
        {movie.laufzeit_minuten !== null && <p className="genres">{t("Laufzeit")}: {formatNumber(movie.laufzeit_minuten)} {t("Min.")}</p>}
        {play && play.dateien.length > 0 && (
          <div className="play">
            <button className="primary" onClick={abspielen}>{t("Abspielen")}</button>
            {play.dateien.length > 1 && (
              <select value={dateiIdx} onChange={(e) => setDateiIdx(Number(e.target.value))} aria-label={t("Datei")}>
                {play.dateien.map((d, i) => (
                  <option key={d.pfad} value={i}>{d.pfad.split("/").pop()}</option>
                ))}
              </select>
            )}
            <span className="play-ziel">{t("Ziel:")} {ziel}</span>
          </div>
        )}
        {movie.overview && <p className="overview">{movie.overview}</p>}
        {movie.genres.length > 0 && (
          <p className="genres">{t("Genres:")} {movie.genres.map((g) => (
            <button key={g} className="chip" onClick={onSelectGenre ? () => onSelectGenre(g) : undefined}>{g}</button>
          ))}</p>
        )}
        {(movie.tmdb_bewertung !== null || imdb) && (
          <p className="genres">
            {movie.tmdb_bewertung !== null && (
              <span>TMDb: {formatNumber(movie.tmdb_bewertung, 1)}{movie.tmdb_stimmen ? ` (${formatNumber(movie.tmdb_stimmen)} ${t(movie.tmdb_stimmen === 1 ? "Stimme" : "Stimmen")})` : ""}</span>
            )}
            {movie.tmdb_bewertung !== null && imdb && " · "}
            {imdb && <span>{imdb}</span>}
          </p>
        )}
        {movie.land.length > 0 && (
          <p className="genres">{t("Land:")} {movie.land.map((l) => (
            <button key={l} className="chip" onClick={onSelectLand ? () => onSelectLand(l) : undefined}>{l}</button>
          ))}</p>
        )}
        {movie.regisseure.length > 0 && (
          <p className="genres">{t("Regie:")} {movie.regisseure.map((r) => (
            <button key={r} className="chip" onClick={onSelectRegisseur ? () => onSelectRegisseur(r) : undefined}>{r}</button>
          ))}</p>
        )}
        {movie.autoren.length > 0 && <p className="genres">{t("Autoren:")} {movie.autoren.join(", ")}</p>}
        {movie.cast.length > 0 && (
          <>
            <div className="cast-head">
              <span>{t("Besetzung:")}</span>
              <button onClick={() => setShowPictures((v) => !v)}>
                {showPictures ? t("Bilder ausblenden (P)") : t("Bilder zeigen (P)")}
              </button>
            </div>
            <ul className="cast-list">
              {movie.cast.map((c, i) => (
                <li
                  key={i}
                  className={`cast-item${onSelectActor ? " clickable" : ""}`}
                  onClick={onSelectActor ? () => onSelectActor(c.name) : undefined}
                  title={onSelectActor ? `${t("In Schauspieler-Filter übernehmen")}: ${c.name}` : undefined}
                >
                  {showPictures && (
                    <img
                      className="cast-photo"
                      src={api.actorImageUrl(c.name)}
                      alt={c.name}
                      loading="lazy"
                      onError={(e) => ((e.target as HTMLImageElement).style.display = "none")}
                    />
                  )}
                  <span>{c.name}{c.rolle ? ` → ${c.rolle}` : ""}</span>
                </li>
              ))}
            </ul>
          </>
        )}
        <p>{t("Durchschnitt:")} ★ {movie.avg_rating === null ? "–" : formatNumber(movie.avg_rating, 1)} ({formatNumber(movie.rating_count)} {t(movie.rating_count === 1 ? "Bewertung" : "Bewertungen")})</p>

        <div className="rating">
          <span>{t("Meine Bewertung:")}</span>
          {[1, 2, 3, 4, 5].map((n) => (
            <button
              key={n}
              className={movie.my_rating === n ? "star active" : "star"}
              onClick={() => change(() => api.setRating(movie.tmdb_id, n), t("Bewertung gespeichert."))}
              aria-label={`${n} ${t("Sterne")}`}
            >
              ★
            </button>
          ))}
        </div>

        <div className="status">
          <span>{t("Status:")}</span>
          {STATUS_OPTIONS.map(([value, label]) => (
            <button
              key={value}
              className={movie.my_status === value ? "active" : ""}
              onClick={() => change(() => api.setWatchStatus(movie.tmdb_id, value), t("Status gespeichert."))}
            >
              {t(label)}
            </button>
          ))}
        </div>

        {movie.my_status && movie.my_status !== "neu" && (
          <div className="status-date">
            <span>{t("Statusdatum:")}</span>
            <input
              type="text"
              inputMode="numeric"
              placeholder="TT.MM.JJJJ"
              value={statusDate}
              onChange={(e) => setStatusDate(e.target.value)}
              aria-label={t("Statusdatum:")}
            />
            <button onClick={() => void saveStatusDate()}>{t("Datum speichern")}</button>
          </div>
        )}

        {canEdit && <div className="enrich">
          <button className="primary" onClick={enrich} disabled={enrichBusy}>
            {enrichBusy ? t("Vervollständige …") : t("Fehlende Daten nachtragen")}
          </button>
          {enrichMsg && <span>{enrichMsg}</span>}
        </div>}

        <div className="note">
          <textarea value={note} onChange={(e) => setNote(e.target.value)} placeholder={t("Notiz…")} />
          <button onClick={() => change(() => api.setNote(movie.tmdb_id, note), t("Notiz gespeichert."))}>{t("Notiz speichern")}</button>
          {movie.my_note && <button onClick={() => change(() => api.deleteNote(movie.tmdb_id), t("Notiz gelöscht."))}>{t("Notiz löschen")}</button>}
        </div>

        <div className="lists">
          <span>{t("In meinen Listen:")}</span>
          {lists.map((l) => (
            <label key={l.id}>
              <input type="checkbox" checked={inLists.has(l.id)} onChange={() => void toggleList(l.id)} /> {l.name}
            </label>
          ))}
          {lists.length === 0 && <span className="muted">{t("Noch keine Listen – unter „Listen“ anlegen.")}</span>}
        </div>

        {saved && <p className={savedIsError ? "error" : "ok"}>{saved}</p>}
        <button onClick={onClose}>{t("Schließen")}</button>
      </div>
    </div>
  );
}
