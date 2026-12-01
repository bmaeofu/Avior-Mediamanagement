import type { Movie } from "../api";
import { assetUrl } from "../assets";
import { t, useLocale } from "../i18n";

export default function MovieCard({ movie, onClick }: { movie: Movie; onClick: () => void }) {
  useLocale();
  return (
    <button className="card" onClick={onClick} aria-label={movie.titel}>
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
          {movie.imdb_bewertung !== null && <span aria-label={t("IMDb-Bewertung")}>IMDb {movie.imdb_bewertung.toFixed(1)}</span>}
          {movie.my_status && <span className="status-badge">{movie.my_status}</span>}
        </div>
      </div>
    </button>
  );
}
