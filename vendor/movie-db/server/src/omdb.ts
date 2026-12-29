export interface OmdbRating {
  bewertung: number;
  stimmen: number | null;
}

export interface OmdbClient {
  /** IMDb-Bewertung + Stimmen zu einer imdb_id; null bei fehlendem Eintrag oder Abruf-Fehler (best effort). */
  rating(imdbId: string | null): Promise<OmdbRating | null>;
}

export function createOmdbClient(options: {
  apiKey: string;
  fetchImpl?: typeof fetch;
  timeoutMs?: number;
}): OmdbClient {
  const fetchImpl = options.fetchImpl ?? fetch;
  const timeoutMs = options.timeoutMs ?? 5000;

  return {
    async rating(imdbId: string | null): Promise<OmdbRating | null> {
      if (!imdbId) return null;
      try {
        const u = new URL("https://www.omdbapi.com/");
        u.searchParams.set("apikey", options.apiKey);
        u.searchParams.set("i", imdbId);
        const res = await fetchImpl(u, { signal: AbortSignal.timeout(timeoutMs) });
        const data = (await res.json().catch(() => null)) as {
          Response?: string;
          imdbRating?: string;
          imdbVotes?: string | number;
        } | null;
        if (!data || data.Response !== "True") return null;
        const r = Number(data.imdbRating);
        if (!Number.isFinite(r) || r <= 0) return null;
        const votesRaw = String(data.imdbVotes ?? "").trim();
        const votes = /^(?:\d+|\d{1,3}(?:,\d{3})+)$/.test(votesRaw) ? Number(votesRaw.replace(/,/g, "")) : NaN;
        return {
          bewertung: Math.round(r * 10) / 10,
          stimmen: Number.isSafeInteger(votes) ? votes : null,
        };
      } catch {
        return null;
      }
    },
  };
}
