import { useEffect, useState } from "react";

export type DuplicateReference = {
  kind: "pending" | "published" | "rejected"; hash: string; name?: string; year?: string;
  captured?: string | null; width?: number; height?: number; dist?: number;
};
type Duplicate = { id: string; name: string; captured: string | null; width?: number; height?: number; size?: number; preview: boolean; dist: number };
type Group = { id: string; reference: DuplicateReference; duplicates: Duplicate[] };

const res = (c: { width?: number; height?: number }) => c.width && c.height ? `${c.width}×${c.height}` : "?";
const sizeLabel = (size?: number) => size == null ? "" : size >= 1048576 ? `${(size / 1048576).toFixed(1)} MB` : `${Math.round(size / 1024)} KB`;

function RefTile({ reference }: { reference: DuplicateReference }) {
  if (reference.kind === "published") {
    return <figure className="tile"><span className="frame">
      <img loading="lazy" alt="" src={`/api/albums/${reference.year}/media?name=${encodeURIComponent(reference.name ?? "")}&thumbnail=true`} />
      <span className="tag">Published · {reference.year}</span></span>
      <strong>{reference.name}</strong>
      <span className="caption">{res(reference)}{reference.dist != null ? ` · Hamming ${reference.dist}/64` : ""}</span></figure>;
  }
  if (reference.kind === "pending") {
    return <figure className="tile"><span className="frame">
      <img loading="lazy" alt="" src={`/api/inbox/${reference.hash}/preview`} />
      <span className="tag ref">Reference · largest</span></span>
      <strong>{reference.name}</strong>
      <span className="caption">{reference.captured?.slice(0, 10) ?? "Undated"} · {res(reference)}</span></figure>;
  }
  return <figure className="tile"><span className="frame placeholder">
    <span className="tag warn">Rejected</span></span>
    <strong>{reference.name ?? reference.hash.slice(0, 12)}</strong>
    <span className="caption">no image retained</span></figure>;
}

export function Duplicates() {
  const [groups, setGroups] = useState<Group[] | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    let active = true;
    setError("");
    fetch("/api/duplicates", { cache: "no-store" })
      .then(response => { if (!response.ok) throw new Error("Could not load duplicates."); return response.json(); })
      .then(data => { if (active) setGroups(data.groups); })
      .catch(err => { if (active) setError(err instanceof Error ? err.message : "Could not load duplicates."); });
    return () => { active = false; };
  }, [refresh]);

  async function compare(group: Group) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const response = await fetch("/api/reviews", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ duplicate_group: { ids: group.duplicates.map(c => c.id),
          reference: { kind: group.reference.kind, hash: group.reference.hash } } }) });
      if (!response.ok) {
        const detail = (await response.json().catch(() => null))?.detail;
        throw new Error(detail || "Could not start the review.");
      }
      window.location.hash = "#inbox";
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not start the review.");
      setRefresh(n => n + 1);
    } finally {
      setBusy(false);
    }
  }

  const duplicateCount = groups?.reduce((n, g) => n + g.duplicates.length, 0) ?? 0;
  return <main>
    <div className="heading"><div><h1>Duplicates</h1>
      <p role="status">{groups
        ? `${groups.length} ${groups.length === 1 ? "group" : "groups"} · ${duplicateCount} pending ${duplicateCount === 1 ? "copy" : "copies"} · perceptual hash ≤ 10/64 · a match is a suggestion, never auto-rejected`
        : "Opening…"}</p></div>
      <button className="secondary" disabled={busy} onClick={() => setRefresh(n => n + 1)}>Refresh</button>
    </div>
    {error && <p className="notice" role="alert">{error}</p>}
    {groups && groups.length === 0 &&
      <p className="empty">No possible copies found. Photos are fingerprinted when they are scanned.</p>}
    <ul className="dup-rows">{groups?.map(group => {
      const ref = group.reference;
      const rest = ref.kind === "pending" ? group.duplicates.filter(c => c.id !== ref.hash) : group.duplicates;
      const shown = rest.length ? rest : group.duplicates;
      const first = shown[0];
      const match = ref.kind === "published" ? `${ref.year}/${ref.name}`
        : ref.kind === "rejected" ? `rejected ${ref.name ?? ""}` : "pending items";
      return <li className="dup-row" key={group.id}>
        <RefTile reference={ref} />
        <span className="vs" aria-hidden="true">≈</span>
        <figure className="tile"><span className="frame">{first.preview
          ? <img loading="lazy" alt="" src={`/api/inbox/${first.id}/preview`} />
          : <span className="placeholder">Preview unavailable</span>}
          <span className="tag">Pending copy</span>
          {shown.length > 1 && <span className="more">+{shown.length - 1} more</span>}</span>
          <strong>{first.name}</strong>
          <span className="caption">{first.captured?.slice(0, 10) ?? "Undated"} · {res(first)}{sizeLabel(first.size) ? ` · ${sizeLabel(first.size)}` : ""}</span></figure>
        <span className="dup-meta"><strong>Possible copy · {group.duplicates.length} pending {group.duplicates.length === 1 ? "copy" : "copies"}</strong>
          <small>{group.duplicates.map(c => res(c)).join(" · ")} · match: {match} · best Hamming {Math.min(...group.duplicates.map(c => c.dist))}/64</small></span>
        <span className="dup-actions"><small>Compare opens a fixed review of all pending copies</small>
          <button className="scan" disabled={busy} onClick={() => void compare(group)}>Compare</button></span>
      </li>;
    })}</ul>
  </main>;
}
