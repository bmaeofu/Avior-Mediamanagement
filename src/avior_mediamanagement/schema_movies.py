"""Persisted Movie DB tables after the vendored server's SQLite migrations."""

TABLES: dict[str, tuple[str, dict[str, str]]] = {
    "filmdatenbank.db.users": (
        "Local Movie DB identities for attribution and list ownership. The main app handles login, "
        "personal ratings, watch status and notes.",
        {
            "id": "INTEGER Local primary key, not the main app account ID.",
            "name": "TEXT Unique local display name; legacy accounts can match by name or email local part.",
            "password_hash": "TEXT Sensitive legacy credential field; proxied accounts use a disabled marker.",
            "is_admin": "INTEGER Movie DB admin flag (1 yes, 0 no), synced from the main app.",
            "created_at": "TEXT Local identity creation time (UTC).",
            "oidc_sub": "TEXT Unique identity ID forwarded by the main app; NULL for unlinked legacy users.",
        },
    ),
    "filmdatenbank.db.movies": (
        "One title per numeric key, from TMDB, Kodi or manual entry. Collection membership is separate. "
        "Empty JSON arrays mean no recorded entries; ratings are public, not personal.",
        {
            "tmdb_id": "INTEGER Primary key across both media types; positive TMDB ID or negative local manual ID.",
            "titel": "TEXT Display title, not necessarily the original title.",
            "jahr": "INTEGER Release or first-air year; NULL if unknown.",
            "medientyp": "TEXT film (TMDB movie) or serie (TMDB TV series); determines TMDB lookup type.",
            "genres": "TEXT JSON array of genre names.",
            "poster_url": "TEXT Poster URL; NULL allows local poster lookup via file paths.",
            "overview": "TEXT Plot synopsis; NULL if absent.",
            "tmdb_json": "TEXT JSON metadata snapshot; Kodi may supply only imdb_id, manual entries an empty object.",
            "tmdb_bewertung": "REAL TMDB average score (0–10); NULL if unknown.",
            "tmdb_stimmen": "INTEGER TMDB vote count; NULL if unknown.",
            "imdb_bewertung": "REAL IMDb score (0–10); NULL if unknown.",
            "imdb_stimmen": "INTEGER IMDb vote count; NULL if unknown.",
            "source": "TEXT Entry origin: user (default, including manual) or kodi; not the last update source.",
            "datei_pfade": "TEXT JSON array of known Kodi media file paths, not proof of current availability.",
            "tmdb_fehler": "TEXT TMDB lookup flag: 404 means missing under this ID/type; NULL means no recorded error.",
            "zuletzt_aktualisiert": "TEXT Metadata or file-path update time (UTC), not collection addition time.",
            "land": "TEXT JSON array of production countries; TMDB may fall back to origin countries.",
            "regisseure": "TEXT JSON array of director names.",
            "autoren": "TEXT JSON array of writer names.",
            "cast": "TEXT JSON array of {name, rolle} actor and role pairs; name links to actors if available.",
            "laufzeit_minuten": "INTEGER Runtime in minutes; TMDB series use the first episode runtime; NULL if unknown.",
        },
    ),
    "filmdatenbank.db.collection": (
        "Shared Movie DB collection, one membership per added title. Not a personal watch list or file inventory.",
        {
            "tmdb_id": "INTEGER Primary key referencing movies.tmdb_id; deleting the title removes membership.",
            "added_by": "INTEGER users.id of contributor (admin for Kodi sync); NULL if unknown or user deleted.",
            "added_at": "TEXT Time added to the shared collection (UTC).",
        },
    ),
    "filmdatenbank.db.lists": (
        "One private, user-created Movie DB list; titles are linked through list_items.",
        {
            "id": "INTEGER List primary key.",
            "owner_id": "INTEGER Local users.id; deleting the owner deletes the list.",
            "name": "TEXT Owner-assigned list name, not a unique identifier.",
            "created_at": "TEXT List creation time (UTC).",
        },
    ),
    "filmdatenbank.db.list_items": (
        "One unordered membership per (list_id, tmdb_id), independent of shared collection membership.",
        {
            "list_id": "INTEGER References lists.id; deleting the list removes its memberships.",
            "tmdb_id": "INTEGER References movies.tmdb_id; deleting the title removes its memberships.",
        },
    ),
    "filmdatenbank.db.search_cache": (
        "Shared TMDB search results per query. Fresh for seven days; stale results can serve as fallback on failure.",
        {
            "query": "TEXT Primary key: trimmed search string, case preserved.",
            "tmdb_json": "TEXT JSON array of mapped film and series search hits, not necessarily saved titles.",
            "cached_at": "TEXT Last successful cache write (UTC), used to determine freshness.",
        },
    ),
    "filmdatenbank.db.actors": (
        "Actor photos from Kodi or imports, one per name rather than person ID. Namesakes share the lookup key.",
        {
            "name": "TEXT Primary key matching the actor name in movies.cast.",
            "bild": "TEXT External HTTP(S) image URL or local media image path.",
            "zuletzt_aktualisiert": "TEXT Photo reference update time (UTC).",
        },
    ),
}
