import { useEffect, useRef, useState } from "react";
import { FavoriteRating, type MetadataChange } from "./FavoriteRating";
import { shortcutHint, usePreviewKeys } from "./previewKeys";
import { moveToTrash } from "./Trash";
import { Media } from "./Media";

type Asset = { name: string; version: string; kind: "photo" | "video" };
type Keeper = Asset & { rating?: number; favorite?: boolean; modified: string; metadata_error?: boolean };
type Gallery = {
  year: string; albums: { year: string; count: number; cover: Asset | null }[]; items: Keeper[];
};

function mediaUrl(year: string, asset: Asset) {
  return `/api/albums/${year}/media?` + new URLSearchParams({name: asset.name, v: asset.version});
}

function Thumbnail({ url }: { url: string }) {
  const [failed, setFailed] = useState(false);
  return failed ? <span className="placeholder">Preview unavailable</span> :
    <img alt="" loading="lazy" src={url + "&thumbnail=true"} onError={() => setFailed(true)} />;
}

export function YearAlbums() {
  const previewHeading = useRef<HTMLHeadingElement>(null);
  const [saving, setSaving] = useState(false);
  const [loading, setLoading] = useState(true);
  const [year, setYear] = useState("");
  const [data, setData] = useState<Gallery | null>(null);
  const [selected, setSelected] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    setError("");
    setLoading(true);
    async function load() {
      try {
        const response = await fetch("/api/albums" + (year ? "?year=" + year : ""), {
          cache: "no-store", signal: controller.signal,
        });
        if (!response.ok) throw new Error((await response.json()).detail || "Could not load the yearly folders.");
        const result: Gallery = await response.json();
        if (!controller.signal.aborted) setData(result);
      } catch (e) {
        if (!controller.signal.aborted) {
          setData(null);
          setError(e instanceof Error ? e.message : "Could not load the yearly folders.");
        }
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }
    void load();
    return () => controller.abort();
  }, [year, refresh]);

  const item = data?.items.find(asset => asset.version === selected);
  useEffect(() => {
    if (selected) previewHeading.current?.focus();
  }, [selected]);
  async function edit(change: MetadataChange) {
    if (!data || !item || saving || loading || item.metadata_error) return;
    setSaving(true);
    setError("");
    try {
      const query = new URLSearchParams({ name: item.name, v: item.version });
      const response = await fetch(`/api/albums/${data.year}/metadata?${query}`, {
        method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(change),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Could not save the XMP sidecar.");
      setData(previous => previous && { ...previous, items: previous.items.map(asset =>
        asset.version === item.version ? { ...asset, ...result } : asset) });
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not save the XMP sidecar.");
    } finally {
      setSaving(false);
    }
  }
  async function remove() {
    if (!data || !item || saving || loading) return;
    if (!window.confirm(`Move ${data.year}/${item.name} to local Trash? You can restore it later.

The original stays in the input folder.`)) return;
    setSaving(true);
    setNotice("");
    setError("");
    try {
      await moveToTrash(data.year, item.name, item.version);
      setSelected("");
      setNotice(`Moved ${data.year}/${item.name} to Trash.`);
      setRefresh(n => n + 1);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not move the item to Trash.");
    } finally {
      setSaving(false);
    }
  }
  usePreviewKeys(!!item, saving || loading, error, key => {
    if (!data || !item) return;
    if (key === "ArrowLeft" || key === "ArrowRight") {
      const next = data.items[data.items.indexOf(item) + (key === "ArrowLeft" ? -1 : 1)];
      if (next) setSelected(next.version);
    } else if (key === " ") void edit({ favorite: !item.favorite });
    else void edit({ rating: Number(key) });
  }, remove);
  return <main className="albums">
    <div className="heading"><h1>Accepted years</h1>
      <button className="secondary" disabled={saving || loading} onClick={() => setRefresh(n => n + 1)}>Refresh</button></div>
    {notice && <p role="status">{notice} <a href="#trash">Open Trash</a></p>}
    {error && <p className="notice" role="alert">{error}</p>}
    {!data && !error && <p role="status">Opening yearly folders…</p>}
    {data && <>
      <div className="album-covers" role="group" aria-label="Year albums">{data.albums.map(album =>
        <button className="album-cover" disabled={saving} key={album.year} aria-pressed={data.year === album.year}
          aria-label={`${album.year} · ${album.count} accepted`} onClick={() => {
            setYear(album.year);
            setSelected("");
          }}>
          <span className="frame">{album.cover &&
            <Thumbnail key={album.cover.version} url={mediaUrl(album.year, album.cover)} />}
            <span className="album-label"><strong>{album.year}</strong> · {album.count}</span>
          </span>
        </button>)}</div>
      <section aria-label={"Accepted in " + data.year}><h2>{data.year} <small>{data.items.length} accepted</small></h2>
        {data.items.length === 0 && <p className="empty">No accepted photos or videos for {data.year}.</p>}
        {item && <div className="album-detail">
          <div className="preview-heading"><h3 ref={previewHeading} tabIndex={-1}>{item.name}</h3>
            <button className="secondary" disabled={saving} onClick={() => {
              setSelected("");
              document.getElementById("asset-" + item.version)?.focus();
            }}>Close preview</button></div>
          <Media key={item.version} name={item.name} kind={item.kind} source={mediaUrl(data.year, item)}
            poster={mediaUrl(data.year, item) + "&thumbnail=true"} />
          <div className="decision-controls album-metadata" role="group" aria-label="Accepted item metadata">
            <FavoriteRating favorite={!!item.favorite} rating={item.rating ?? 0}
              saving={saving || loading || !!item.metadata_error} decide={edit} />
            <button className="secondary trash-action" aria-keyshortcuts="Delete" disabled={saving || loading} onClick={remove}>Move to trash</button>
          </div>
          <p className="film-mark">{shortcutHint} · Del Move to trash</p>
          <p>Modified {new Date(item.modified).toLocaleString()}</p>
        </div>}
        <div className="grid">{data.items.map(asset =>
          <button className="tile" disabled={saving} id={"asset-" + asset.version} key={asset.version} aria-pressed={selected === asset.version}
            onClick={() => setSelected(asset.version)}>
            <span className="frame"><Thumbnail url={mediaUrl(data.year, asset)} />
              {asset.kind === "video" && <span className="video">▶ Video</span>}</span>
            <strong>{asset.name}</strong>
            <span className="film-mark">{asset.metadata_error ? "XMP unavailable" :
              [asset.rating ? `${asset.rating} ★` : "", asset.favorite ? "♥ Favorite" : ""].filter(Boolean).join(" · ")}</span>
          </button>)}</div>
      </section>
    </>}
  </main>;
}
