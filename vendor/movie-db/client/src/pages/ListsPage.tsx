import { useEffect, useState, type FormEvent } from "react";
import { api, type ListSummary, type Movie } from "../api";
import { assetUrl } from "../assets";
import { withUserData } from "../userdata";
import { t, useLocale } from "../i18n";

export default function ListsPage() {
  useLocale();
  const [lists, setLists] = useState<ListSummary[]>([]);
  const [openList, setOpenList] = useState<number | null>(null);
  const [items, setItems] = useState<Movie[]>([]);
  const [newName, setNewName] = useState("");
  const [error, setError] = useState("");

  async function load() {
    setLists(await api.lists());
  }

  useEffect(() => {
    void load();
  }, []);

  async function open(id: number) {
    if (openList === id) {
      setOpenList(null);
      return;
    }
    setOpenList(id);
    setItems(await withUserData((await api.listItems(id)).items));
  }

  async function create(e: FormEvent) {
    e.preventDefault();
    setError("");
    try {
      await api.createList(newName);
      setNewName("");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("Fehler"));
    }
  }

  async function rename(list: ListSummary) {
    const name = window.prompt(t("Neuer Name:"), list.name);
    if (!name || name.trim() === "") return;
    await api.renameList(list.id, name.trim());
    await load();
  }

  async function remove(list: ListSummary) {
    if (!window.confirm(`${t("Löschen")}: „${list.name}“?`)) return;
    await api.deleteList(list.id);
    if (openList === list.id) setOpenList(null);
    await load();
  }

  async function removeItem(tmdbId: number) {
    if (!openList) return;
    await api.removeFromList(openList, tmdbId);
    setItems(await withUserData((await api.listItems(openList)).items));
  }

  return (
    <main className="page">
      <h2>{t("Meine Listen")}</h2>
      <form onSubmit={create} className="filterbar">
        <input placeholder={t("Neue Liste…")} value={newName} onChange={(e) => setNewName(e.target.value)} />
        <button type="submit" className="primary">{t("Liste anlegen")}</button>
      </form>
      {error && <p className="error">{error}</p>}

      {lists.length === 0 && <p className="empty">{t("Noch keine Listen angelegt.")}</p>}

      {lists.map((l) => (
        <div key={l.id}>
          <div className="list-row">
            <button className="list-name" onClick={() => void open(l.id)}>
              {l.name} ({l.item_count})
            </button>
            <div className="actions">
              <button onClick={() => void rename(l)}>{t("Umbenennen")}</button>
              <button onClick={() => void remove(l)}>{t("Löschen")}</button>
            </div>
          </div>
          {openList === l.id && (
            <div className="grid">
              {items.map((m) => (
                <div key={m.tmdb_id} className="card">
                  {m.poster_url ? (
                    <img src={assetUrl(m.poster_url) ?? ""} alt={m.titel} loading="lazy" />
                  ) : (
                    <div className="no-poster">{m.titel}</div>
                  )}
                  <div className="card-info">
                    <h3>{m.titel} {m.jahr ? `(${m.jahr})` : ""}</h3>
                    <button onClick={() => void removeItem(m.tmdb_id)}>{t("Entfernen")}</button>
                  </div>
                </div>
              ))}
              {items.length === 0 && <p className="empty">{t("Liste ist leer – Film im Detail-Modal hinzufügen.")}</p>}
            </div>
          )}
        </div>
      ))}
    </main>
  );
}
