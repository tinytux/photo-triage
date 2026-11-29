import { useEffect, useRef } from "react";

import { FavoriteRating } from "./FavoriteRating";
import { shortcutHint, usePreviewKeys } from "./previewKeys";
import { Media } from "./Media";

export type Item = {
  id: string; name: string; kind: "photo" | "video"; captured: string | null;
  preview: boolean; rating: number; favorite: boolean;
};
type Decision = { rejected: boolean; favorite: boolean; rating: number; year: string };
export type Review = {
  id: string; first: string | null; last: string | null; ids: string[]; selected: string;
  publication?: object; view: "inbox" | "review"; decisions: Record<string, Partial<Decision>>;
};
type Props = {
  review: Review; items: Item[]; saving: boolean; error: string;
  select: (id: string) => void; decide: (change: Partial<Decision>, advanceOnReject?: boolean) => void;
};

export function LargePreview({ review, items, saving, error, select, decide }: Props) {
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

  const decision = { rejected: false, favorite: current?.favorite ?? false, rating: current?.rating ?? 0, ...review.decisions[review.selected] };
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => { heading.current?.focus({ preventScroll: true }); }, [review.selected]);
  usePreviewKeys(!!current, saving, error, key => {
    if (key === "ArrowLeft" || key === "ArrowRight") {
      const next = review.ids[index + (key === "ArrowLeft" ? -1 : 1)];
      if (next) select(next);
    } else if (key === " ") decide({ favorite: !decision.favorite });
    else if (key === "Delete") decide({ rejected: !decision.rejected }, !decision.rejected);
    else decide({ rating: Number(key) });
  });
  if (!current) return <p role="alert">The selected item is unavailable.</p>;
  return <section className="large-preview" aria-label="Large preview">
    <div className="preview-heading"><h2 ref={heading} tabIndex={-1}>{current.name}</h2>
      <strong aria-live="polite">{review.ids.length - rejected} to keep · {rejected} rejected</strong></div>
    <Media key={current.id} name={current.name} kind={current.kind}
      source={`/api/reviews/${review.id}/items/${current.id}/media`}
      poster={current.preview ? `/api/inbox/${current.id}/preview` : undefined} />
    <div className="decision-bar">
      <div role="group" aria-label="Review decisions" className="decision-controls">
        <button className="secondary reject" disabled={saving} aria-pressed={decision.rejected}
          aria-keyshortcuts="Delete" onClick={() => decide({ rejected: !decision.rejected })}>{decision.rejected ? "Undo rejection" : "Reject"}</button>
        <FavoriteRating favorite={decision.favorite} rating={decision.rating} saving={saving} decide={decide} />
        {!current.captured && !decision.rejected && <form key={current.id} className="decision-controls"
          onSubmit={event => {
            event.preventDefault();
            const year = new FormData(event.currentTarget).get("year");
            if (!saving && typeof year === "string") decide({ year });
          }}>
          <label>Archive year <input name="year" type="text" inputMode="numeric" pattern="[1-9][0-9]{3}"
            required maxLength={4} size={4} placeholder="YYYY" title="Enter a four-digit year"
            defaultValue={decision.year ?? ""} disabled={saving} /></label>
          <button className="secondary" disabled={saving}>Assign year</button>
        </form>}
      </div>
      <div className="decision-controls">
        <button className="secondary" disabled={saving || index === 0} onClick={() => select(review.ids[index - 1])}>Previous</button>
        <button className="secondary" disabled={saving || index === review.ids.length - 1} onClick={() => select(review.ids[index + 1])}>Next</button>
      </div>
    </div>
    <p className="film-mark">{shortcutHint} · Del {decision.rejected ? "Undo rejection" : index + 1 < review.ids.length ? "Reject and go to next" : "Reject"}</p>
    <div className="filmstrip" aria-label="Review thumbnails" ref={strip}>
      {review.ids.map(id => {
        const item = byId.get(id);
        if (!item) return null;
        const d = review.decisions[id];
        const marks = [d?.rejected && "Rejected", !item.captured && !d?.rejected && (d?.year ?? "Needs year"),
          (d?.favorite ?? item.favorite) && "♥",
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
