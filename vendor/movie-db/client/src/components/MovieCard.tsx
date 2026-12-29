import type { Movie } from "../api";
import { assetUrl } from "../assets";
import { formatImdb, t, useLocale } from "../i18n";

export default function MovieCard({ movie, onClick }: { movie: Movie; onClick: () => void }) {
  useLocale();
  const imdb = formatImdb(movie.imdb_bewertung, movie.imdb_stimmen);
  return (
    <button className="card" onClick={onClick} aria-label={imdb ? `${movie.titel}, ${imdb}` : movie.titel}>
      {movie.poster_url ? (
        <img src={assetUrl(movie.poster_url) ?? ""} alt={movie.titel} loading="lazy" />
      ) : (
        <div className="no-poster">{movie.titel}</div>
      )}
      <div className="card-info">
        <h3>{movie.titel} {movie.jahr ? `(${movie.jahr})` : ""}</h3>
        <div className="meta">
          <span>{movie.medientyp === "film" ? t("Film") : t("Serie")}</span>
          {movie.source === "kodi" && <span className="status-badge">Kodi</span>}
          {movie.laufzeit_minuten !== null && <span aria-label={t("Laufzeit")}>{movie.laufzeit_minuten} {t("Min.")}</span>}
          <span aria-label={t("Durchschnittsbewertung")}>★ {movie.avg_rating ?? "–"} ({movie.rating_count})</span>
          {movie.tmdb_bewertung !== null && <span aria-label={t("TMDB-Bewertung")}>TMDb {movie.tmdb_bewertung.toFixed(1)}</span>}
          {imdb && <span>{imdb}</span>}
          {movie.my_status && <span className="status-badge">{movie.my_status}</span>}
        </div>
      </div>
    </button>
  );
}
