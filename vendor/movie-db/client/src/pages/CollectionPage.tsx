import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import RangeFilter from "../components/RangeFilter";
import { useSearchParams } from "react-router-dom";
import { api, ENRICH_FELD_LABELS, type EnrichField, type Movie } from "../api";
import MovieCard from "../components/MovieCard";
import SearchModal from "../components/SearchModal";
import MovieDetailModal from "../components/MovieDetailModal";
import { withUserData } from "../userdata";
import { t, useLocale } from "../i18n";

const SEITENGROESSE = 60;
const ranges = {
  jahr: { label: "Jahr", min: 1888, max: 2100, step: 1 },
  tmdb: { label: "TMDb", min: 0, max: 10, step: 0.1 },
  imdb: { label: "IMDb", min: 0, max: 10, step: 0.1 },
  rating: { label: "Benutzerwertung", min: 1, max: 5, step: 0.5 },
  runtime: { label: "Laufzeit", min: 0, max: 10080, step: 1 },
};

function selectedValues(raw: string | null) {
  return [...new Set(raw?.split("|").map((value) => value.trim()).filter(Boolean))];
}

function MultiFilter({ label, all, options, selected, display = (value) => value, onChange }: {
  label: string;
  all: string;
  options: string[];
  selected: string[];
  display?: (value: string) => string;
  onChange: (values: string[]) => void;
}) {
  return (
    <div className="multi-filter" role="group" aria-label={label}>
      <select aria-label={label} value={selected.length ? "|" : ""} onChange={(event) => {
        const value = event.target.value;
        onChange(value ? [...selected, value] : []);
      }}>
        {selected.length > 0 && <option value="|" disabled>{label} ({selected.length})</option>}
        <option value="">{all}</option>
        {options.map((value) => (
          <option key={value} value={value} disabled={selected.includes(value)}>{display(value)}</option>
        ))}
      </select>
      {selected.map((value) => (
        <button key={value} type="button" aria-label={`${t("Filter entfernen")}: ${display(value)}`}
          onClick={() => onChange(selected.filter((item) => item !== value))}>
          {display(value)} <span aria-hidden="true">×</span>
        </button>
      ))}
    </div>
  );
}

export default function CollectionPage() {
  useLocale();
  const [movies, setMovies] = useState<Movie[]>([]);
  const [ladend, setLadend] = useState(false);
  const [searchParams, setSearchParams] = useSearchParams();
  const [q, setQ] = useState(() => searchParams.get("q") ?? "");
  const [text, setText] = useState(() => searchParams.get("text") ?? "");
  const genres = selectedValues(searchParams.get("genre"));
  const genre = genres.join("|");
  const mediaTypes = selectedValues(searchParams.get("medientyp"));
  const medientyp = mediaTypes.join("|");

  function updateSelection(key: "genre" | "medientyp", values: string[]) {
    const next = new URLSearchParams(searchParams);
    if (values.length) next.set(key, values.join("|"));
    else next.delete(key);
    setSearchParams(next, { replace: true });
  }
  const [land, setLand] = useState(() => searchParams.get("land") ?? "");
  const [regisseur, setRegisseur] = useState(() => searchParams.get("regisseur") ?? "");
  const [regisseurInput, setRegisseurInput] = useState(
    () => searchParams.get("regisseur") ?? "",
  );
  const [schauspieler, setSchauspieler] = useState(
    () => searchParams.get("schauspieler") ?? "",
  );
  const [schauspielerInput, setSchauspielerInput] = useState(
    () => searchParams.get("schauspieler") ?? "",
  );
  const [status, setStatus] = useState(() => searchParams.get("status") ?? "");
  const [sort, setSort] = useState(
    () => searchParams.get("sort") || "zuletzt_hinzugefuegt",
  );
  const [bounds, setBounds] = useState<Record<string, string>>(() => {
    const initial: Record<string, string> = {};
    for (const name of Object.keys(ranges)) {
      for (const side of ["min", "max"]) {
        const key = `${name}_${side}`;
        const value = searchParams.get(key) || (name === "jahr" && searchParams.get("jahr"));
        if (value) initial[key] = value;
      }
    }
    return initial;
  });

  function range(name: keyof typeof ranges) {
    const { label, ...limits } = ranges[name];
    const low = `${name}_min`;
    const high = `${name}_max`;
    return (
      <RangeFilter label={t(label)} {...limits} unit={name === "runtime" ? t("Min.") : undefined}
        from={bounds[low] ?? ""} to={bounds[high] ?? ""}
        onChange={(from, to) => setBounds((previous) => {
          const next = { ...previous };
          if (from) next[low] = from;
          else delete next[low];
          if (to) next[high] = to;
          else delete next[high];
          return next;
        })} />
    );
  }
  const [facets, setFacets] = useState<{
    laender: string[];
    regisseure: string[];
    jahre: number[];
    schauspieler: string[];
    genres: string[];
  }>({
    laender: [],
    regisseure: [],
    jahre: [],
    schauspieler: [],
    genres: [],
  });
  const [searchOpen, setSearchOpen] = useState(false);
  const [pendingOpen, setPendingOpen] = useState<number | null>(null);
  const [detail, setDetail] = useState<Movie | null>(null);
  const [count, setCount] = useState<number | null>(null);
  const [total, setTotal] = useState<number | null>(null);
  const fehlt = searchParams.get("fehlt") ?? "";
  const fehltFelder = fehlt.split(",").filter((f): f is EnrichField => f in ENRICH_FELD_LABELS);

  const SORT_LABELS: Record<string, string> = {
    zuletzt_hinzugefuegt: t("Zuletzt hinzugefügt"),
    titel: t("Titel A–Z"),
    jahr: t("Neueste zuerst"),
    bewertung: t("Beste Bewertung"),
    tmdb_bewertung: t("Beste TMDb-Bewertung"),
    imdb_bewertung: t("Beste IMDb-Bewertung"),
    laufzeit_aufsteigend: t("Kürzeste Laufzeit"),
    laufzeit_absteigend: t("Längste Laufzeit"),
  };

  // Alle Filter werden serverseitig ausgewertet; die Liste kommt seitenweise.
  const filters = useMemo(() => {
    const f: Record<string, string> = { sort, ...bounds };
    if (q) f.q = q;
    if (text) f.text = text;
    if (genre) f.genre = genre;
    if (land) f.land = land;
    if (regisseur) f.regisseur = regisseur;
    if (schauspieler) f.schauspieler = schauspieler;
    if (medientyp) f.medientyp = medientyp;
    if (status) f.status = status;
    if (fehlt) f.fehlt = fehlt;
    return f;
  }, [q, text, genre, land, regisseur, schauspieler, medientyp, status, sort, fehlt, bounds]);
  const filterKey = JSON.stringify(filters);
  const requestId = useRef(0);

  const ladeSeite = useCallback(
    async (offset: number) => {
      const id = ++requestId.current;
      setLadend(true);
      try {
        const [frisch, c] = await Promise.all([
          api.collection({ ...filters, limit: String(SEITENGROESSE), offset: String(offset) }),
          offset === 0 ? api.count(filters) : Promise.resolve(null),
        ]);
        if (id !== requestId.current) return;
        const mit = await withUserData(frisch);
        if (id !== requestId.current) return;
        if (c) setCount(c.count);
        setMovies((alt) => (offset === 0 ? mit : [...alt, ...mit]));
      } catch {
        if (id === requestId.current && offset === 0) {
          setMovies([]);
          setCount(null);
        }
      } finally {
        if (id === requestId.current) setLadend(false);
      }
    },
    [filterKey]
  );

  useEffect(() => {
    void ladeSeite(0);
  }, [ladeSeite]);

  // Nach dem Hinzufügen öffnen, sobald der Film auf der ersten Seite auftaucht
  useEffect(() => {
    if (pendingOpen === null) return;
    const m = movies.find((x) => x.tmdb_id === pendingOpen);
    if (!m) return;
    setDetail(m);
    setPendingOpen(null);
  }, [movies, pendingOpen]);

  useEffect(() => {
    api.facets().then(setFacets).catch(() => {});
  }, []);

  useEffect(() => {
    api.count({}).then((c) => setTotal(c.count)).catch(() => {});
  }, []);

  /** Nach einer Änderung am Film: den geladenen Bereich neu holen (ohne die Seite zu verlieren). */
  async function aktualisiere() {
    const limit = Math.min(Math.max(movies.length, SEITENGROESSE), 500);
    const frisch = await withUserData(
      await api.collection({ ...filters, limit: String(limit), offset: "0" })
    );
    setMovies(frisch);
    setDetail((d) => (d ? frisch.find((m) => m.tmdb_id === d.tmdb_id) ?? d : null));
  }

  function resetFilters() {
    if ([...searchParams.keys()].length) {
      setSearchParams({}, { replace: true });
    }
    setQ("");
    setText("");
    setLand("");
    setRegisseur("");
    setRegisseurInput("");
    setSchauspielerInput("");
    setSchauspieler("");
    setBounds({});
    setStatus("");
    setSort("zuletzt_hinzugefuegt");
  }

  function handleAdded(tmdbId: number, titel: string) {
    setSearchOpen(false);
    setPendingOpen(tmdbId);
    // Suche auf den hinzugefügten Film setzen, damit er im Grid sichtbar ist
    resetFilters();
    setQ(titel);
  }

  const hasFilter =
    fehlt !== "" ||
    Object.keys(bounds).length > 0 ||
    q !== "" ||
    text !== "" ||
    genre !== "" ||
    land !== "" ||
    regisseur !== "" ||
    schauspieler !== "" ||
    status !== "" ||
    medientyp !== "" ||
    sort !== "zuletzt_hinzugefuegt";

  return (
    <main className="page">
      <div
        className="filterbar"
        onKeyDown={(e) => {
          if (e.key === "Escape") resetFilters();
        }}
      >
        <input placeholder={t("Titel suchen…")} value={q} onChange={(e) => setQ(e.target.value)} />
        <input placeholder={t("Alle Felder durchsuchen…")} value={text} onChange={(e) => setText(e.target.value)} />
        <MultiFilter label={t("Genre")} all={t("Alle Genres")} options={facets.genres}
          selected={genres} onChange={(values) => updateSelection("genre", values)} />
        <select value={land} onChange={(e) => setLand(e.target.value)}>
          <option value="">{t("Alle Länder")}</option>
          {land && !facets.laender.includes(land) && <option value={land}>{land}</option>}
          {facets.laender.map((l) => (
            <option key={l} value={l}>{l}</option>
          ))}
        </select>
        <input
          list="regisseur-list"
          placeholder={t("Regisseur suchen…")}
          value={regisseurInput}
          onChange={(e) => {
            const v = e.target.value;
            setRegisseurInput(v);
            if (facets.regisseure.includes(v)) setRegisseur(v);
            else setRegisseur("");
          }}
        />
        <datalist id="regisseur-list">
          {facets.regisseure
            .filter((r) => r.toLowerCase().includes(regisseurInput.toLowerCase()))
            .slice(0, 200)
            .map((r) => (
              <option key={r} value={r} />
            ))}
        </datalist>
        <input
          list="schauspieler-list"
          placeholder={t("Schauspieler suchen…")}
          value={schauspielerInput}
          onChange={(e) => {
            const v = e.target.value;
            setSchauspielerInput(v);
            if (facets.schauspieler.includes(v)) setSchauspieler(v);
            else setSchauspieler("");
          }}
        />
        <datalist id="schauspieler-list">
          {facets.schauspieler
            .filter((s) => s.toLowerCase().includes(schauspielerInput.toLowerCase()))
            .slice(0, 200)
            .map((s) => (
              <option key={s} value={s} />
            ))}
        </datalist>
        {schauspieler && schauspieler === schauspielerInput && (
          <img
            className="actor-photo"
            src={api.actorImageUrl(schauspieler)}
            alt={schauspieler}
            title={schauspieler}
            onError={(e) => ((e.target as HTMLImageElement).style.display = "none")}
          />
        )}
        {range("jahr")}
        {range("tmdb")}
        {range("imdb")}
        {range("rating")}
        <MultiFilter label={t("Medientyp")} all={t("Filme & Serien")} options={["film", "serie"]}
          selected={mediaTypes} onChange={(values) => updateSelection("medientyp", values)}
          display={(value) => value === "film" ? t("Filme") : value === "serie" ? t("Serien") : value} />
        <select value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">{t("Jeder Status")}</option>
          <option value="neu">{t("Neu")}</option>
          <option value="schauen">{t("Schauen")}</option>
          <option value="gesehen">{t("Gesehen")}</option>
          <option value="kein_interesse">{t("Kein Interesse")}</option>
        </select>
        {range("runtime")}
        <select value={sort} onChange={(e) => setSort(e.target.value)}>
          <option value="zuletzt_hinzugefuegt">{t("Zuletzt hinzugefügt")}</option>
          <option value="titel">{t("Titel A–Z")}</option>
          <option value="jahr">{t("Neueste zuerst")}</option>
          <option value="bewertung">{t("Beste Bewertung")}</option>
          <option value="tmdb_bewertung">{t("Beste TMDb-Bewertung")}</option>
          <option value="imdb_bewertung">{t("Beste IMDb-Bewertung")}</option>
          <option value="laufzeit_aufsteigend">{t("Kürzeste Laufzeit")}</option>
          <option value="laufzeit_absteigend">{t("Längste Laufzeit")}</option>
        </select>
        <button className="primary" onClick={() => setSearchOpen(true)}>{t("+ Film hinzufügen")}</button>
        <button onClick={resetFilters} disabled={!hasFilter}>{t("Alle anzeigen")}</button>
      </div>

      <p className="stat">
        {count ?? "–"} von {total ?? "–"} Filmen · angezeigt: {movies.length} · Sortierung:{" "}
        {SORT_LABELS[sort] ?? sort}
        {fehltFelder.length > 0 && (
          <span className="status-badge" style={{ marginLeft: "0.5rem" }}>
            {t("Fehlt")}: {fehltFelder.map((f) => t(ENRICH_FELD_LABELS[f])).join(", ")}{" "}
            <button
              onClick={() => {
                const next = new URLSearchParams(searchParams);
                next.delete("fehlt");
                setSearchParams(next, { replace: true });
              }}
              aria-label={t("Filter entfernen")}
            >
              ×
            </button>
          </span>
        )}
      </p>

      {!ladend && movies.length === 0 ? (
        <p className="empty">{t("Keine Filme für diese Auswahl.")}</p>
      ) : (
        <div className="grid">
          {movies.map((m) => (
            <MovieCard key={m.tmdb_id} movie={m} onClick={() => setDetail(m)} />
          ))}
        </div>
      )}

      {movies.length > 0 && movies.length < (count ?? 0) && (
        <p className="stat">
          <button onClick={() => void ladeSeite(movies.length)} disabled={ladend}>
            {ladend ? t("Lädt …") : `${t("Weitere")} ${Math.min(SEITENGROESSE, (count ?? 0) - movies.length)} ${t("laden")}`}
          </button>
        </p>
      )}

      {searchOpen && <SearchModal onClose={() => setSearchOpen(false)} onAdded={(id, titel) => handleAdded(id, titel)} />}
      {detail && (
        <MovieDetailModal
          movie={detail}
          onClose={() => setDetail(null)}
          onChanged={() => void aktualisiere()}
          onSelectActor={(name) => {
            setSchauspieler(name);
            setSchauspielerInput(name);
            setDetail(null);
          }}
          onSelectGenre={(g) => {
            updateSelection("genre", [g]);
            setDetail(null);
          }}
          onSelectLand={(l) => {
            setLand(l);
            setDetail(null);
          }}
          onSelectRegisseur={(r) => {
            setRegisseur(r);
            setRegisseurInput(r);
            setDetail(null);
          }}
        />
      )}
    </main>
  );
}
