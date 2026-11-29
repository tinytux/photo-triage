import { useEffect, useRef, useState } from "react";

export type Item = {
  id: string; name: string; kind: "photo" | "video"; captured: string | null;
  preview: boolean; rating: number; favorite: boolean;
};
type Decision = { rejected: boolean; favorite: boolean; rating: number };
export type Review = {
  id: string; first: string; last: string; ids: string[]; selected: string;
  publication?: object; view: "inbox" | "review"; decisions: Record<string, Partial<Decision>>;
};
type Props = {
  review: Review; items: Item[]; saving: boolean;
  select: (id: string) => void; decide: (change: Partial<Decision>) => void;
};

function Media({ item, reviewId }: { item: Item; reviewId: string }) {
  const [compatible, setCompatible] = useState(false);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const source = `/api/reviews/${reviewId}/items/${item.id}/media`;
  if (failed) return <div className="media-stage fallback">
    {item.preview && <img src={`/api/inbox/${item.id}/preview`} alt="" />}
    <span>{item.kind === "video" ? "Playback unavailable" : "Large preview unavailable"}</span>
  </div>;

  return <div className="media-stage">
    {item.kind === "photo" ? <img src={source} alt={item.name}
      onLoad={() => setLoading(false)} onError={() => setFailed(true)} /> :
      <video key={String(compatible)} src={source + (compatible ? "?compatible=true" : "")}
        poster={item.preview ? `/api/inbox/${item.id}/preview` : undefined}
        controls playsInline preload="auto" aria-label={item.name}
        onLoadedData={() => setLoading(false)} onError={() => {
          if (compatible) setFailed(true);
          else { setCompatible(true); setLoading(true); }
        }} />}
    {loading && <span className="loading-media">{compatible ? "Preparing a playable copy…" : "Loading preview…"}</span>}
  </div>;
}

export function LargePreview({ review, items, saving, select, decide }: Props) {
  const strip = useRef<HTMLDivElement>(null);
  const index = review.ids.indexOf(review.selected);
  const byId = new Map(items.map(item => [item.id, item]));
  const current = byId.get(review.selected);
  const rejected = Object.values(review.decisions).filter(d => d.rejected).length;

  useEffect(() => {
    const film = strip.current;
    const active = film?.querySelector<HTMLButtonElement>('[aria-pressed="true"]');
    if (!film || !active) return;
    const offset = active.getBoundingClientRect().left - film.getBoundingClientRect().left;
    if (offset < 0) film.scrollLeft += offset;
    else if (offset + active.offsetWidth > film.clientWidth) film.scrollLeft += offset + active.offsetWidth - film.clientWidth;
  }, [review.selected]);

  if (!current) return <p role="alert">The selected item is unavailable.</p>;
  const decision = { rejected: false, favorite: current.favorite, rating: current.rating, ...review.decisions[current.id] };
  return <section className="large-preview" aria-label="Large preview">
    <div className="preview-heading"><h2>{current.name}</h2>
      <strong aria-live="polite">{review.ids.length - rejected} to keep · {rejected} rejected</strong></div>
    <Media key={current.id} reviewId={review.id} item={current} />
    <div className="decision-bar">
      <div role="group" aria-label="Review decisions" className="decision-controls">
        <button className="secondary reject" disabled={saving} aria-pressed={decision.rejected}
          onClick={() => decide({ rejected: !decision.rejected })}>{decision.rejected ? "Undo rejection" : "Reject"}</button>
        <button className="secondary favorite" disabled={saving} aria-pressed={decision.favorite}
          onClick={() => decide({ favorite: !decision.favorite })}>{decision.favorite ? "♥" : "♡"} Favorite</button>
        <label>Rating <select value={decision.rating} disabled={saving}
          onChange={event => decide({ rating: Number(event.target.value) })}>
          <option value={0}>Unrated</option>
          {[1, 2, 3, 4, 5].map(n => <option key={n} value={n}>{n} {n === 1 ? "star" : "stars"}</option>)}
        </select></label>
      </div>
      <div className="decision-controls">
        <button className="secondary" disabled={saving || index === 0} onClick={() => select(review.ids[index - 1])}>Previous</button>
        <button className="secondary" disabled={saving || index === review.ids.length - 1} onClick={() => select(review.ids[index + 1])}>Next</button>
      </div>
    </div>
    <div className="filmstrip" aria-label="Review thumbnails" ref={strip}>
      {review.ids.map(id => {
        const item = byId.get(id);
        if (!item) return null;
        const d = review.decisions[id];
        const marks = [d?.rejected && "Rejected", (d?.favorite ?? item.favorite) && "♥",
          (d?.rating ?? item.rating) > 0 && (d?.rating ?? item.rating) + "★"].filter(Boolean).join(" · ");
        return <button key={id} className="tile" title={item.name} aria-pressed={id === current.id}
          aria-disabled={saving} onClick={() => select(id)}>
          <span className="frame">
            {item.preview && <img loading="lazy" src={`/api/inbox/${id}/preview`} alt="" />}
            {item.kind === "video" && <span className="video">▶ Video</span>}
          </span>
          <strong>{item.name}</strong><span className="film-mark">{marks || "Keep"}</span>
        </button>;
      })}
    </div>
  </section>;
}
