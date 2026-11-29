import { useEffect, useState } from "react";

type Entry = { id: string; year: string; name: string; status: string; removed: string };

async function trashRequest<T>(url: string, method: string, body?: object): Promise<T> {
  const response = await fetch(url, { method, cache: "no-store",
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body && JSON.stringify(body) });
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || "Could not complete the trash operation.");
  return result;
}

export function moveToTrash(year: string, name: string, version: string) {
  const query = new URLSearchParams({ name, v: version });
  return trashRequest(`/api/albums/${year}/trash?${query}`, "POST");
}

export function Trash() {
  const [entries, setEntries] = useState<Entry[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [refresh, setRefresh] = useState(0);
  const removable = entries?.filter(entry => entry.status === "trashed" || entry.status === "purging") ?? [];
  useEffect(() => {
    let active = true;
    trashRequest<Entry[]>("/api/trash", "GET").then(rows => {
      if (active) setEntries(rows);
    }).catch(err => { if (active) setError(err.message); });
    return () => { active = false; };
  }, [refresh]);

  async function emptyTrash() {
    const count = removable.length;
    if (!count || busy) return;
    const label = count === 1 ? "1 item" : `${count} items`;
    if (!window.confirm(`Permanently delete ${label} and any associated XMP sidecars from local Trash? This cannot be undone.`)) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const { removed } = await trashRequest<{ removed: number }>("/api/trash/empty", "POST",
        { items: removable.map(entry => entry.id) });
      setNotice(`Permanently removed ${removed} ${removed === 1 ? "item" : "items"}.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not empty Trash.");
    } finally {
      setRefresh(n => n + 1);
      setBusy(false);
    }
  }

  async function complete(entry: Entry) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      if (entry.status === "moving") {
        await moveToTrash(entry.year, entry.name, entry.id);
        setNotice(`Moved ${entry.year}/${entry.name} to Trash.`);
      } else {
        const result = await trashRequest<{ year: string; name: string }>(`/api/trash/${entry.id}/restore`, "POST");
        setNotice(`Restored to ${result.year}/${result.name}.`);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not complete the trash operation.");
    } finally {
      setRefresh(n => n + 1);
      setBusy(false);
    }
  }
  return <main>
    <div className="heading"><h1>Trash</h1><div className="trash-actions">
      <button className="secondary" disabled={busy}
        onClick={() => { setError(""); setRefresh(n => n + 1); }}>Refresh</button>
      <button className="secondary trash-action" disabled={busy || !removable.length} onClick={emptyTrash}>Empty trash</button>
    </div></div>
    {notice && <p role="status">{notice}</p>}
    {error && <p className="notice" role="alert">{error}</p>}
    {!entries && !error && <p>Opening Trash…</p>}
    {entries?.length === 0 && <p className="empty">Trash is empty.</p>}
    <ul className="trash-list">{entries?.map(entry =>
      <li key={entry.id}><div><strong>{entry.year}/{entry.name}</strong>
        <small>Removal requested {new Date(entry.removed).toLocaleString()}</small></div>
        {entry.status === "purging" ? <span>Removal interrupted · Choose Empty trash to resume</span> :
        <button className="secondary" disabled={busy} onClick={() => complete(entry)}>
          {entry.status === "moving" ? "Resume move" : entry.status === "trashed" ? "Restore" : "Resume restore"}
        </button>}</li>)}</ul>
  </main>;
}
