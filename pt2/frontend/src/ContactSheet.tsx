import { useState } from "react";

import { shortcutHint, usePreviewKeys } from "./previewKeys";
import type { Decision, Item, Review } from "./LargePreview";

type Filter = "all" | "keep" | "reject";
type Props = {
  review: Review; items: Item[]; saving: boolean; error: string; keysActive: boolean;
  select: (id: string) => void; decide: (change: Partial<Decision>, advanceOnReject?: boolean) => void;
  openPreview: () => void; compare: () => void; dayLabel: (day: string) => string;
};

const filters: [Filter, string][] = [["all", "All"], ["keep", "Keepers"], ["reject", "Rejects"]];

export function ContactSheet({ review, items, saving, error, keysActive, select, decide, openPreview, compare, dayLabel }: Props) {
  const [filter, setFilter] = useState<Filter>("all");
  const byId = new Map(items.map(item => [item.id, item]));
  const rejectedCount = Object.values(review.decisions).filter(d => d.rejected).length;
  const isRejected = (id: string) => !!review.decisions[id]?.rejected;
  const visible = review.ids.filter(id => filter === "all" || (filter === "reject") === isRejected(id));
  const index = Math.max(0, visible.indexOf(review.selected));
  const photos = review.ids.filter(id => byId.get(id)?.kind === "photo");

  usePreviewKeys(keysActive, saving, error, key => {
    if (key === "ArrowLeft" || key === "ArrowRight") {
      const next = visible[index + (key === "ArrowLeft" ? -1 : 1)];
      if (next) select(next);
    } else if (key === "Enter") openPreview();
    else if (key === " ") {
      const current = byId.get(review.selected);
      decide({ favorite: !(review.decisions[review.selected]?.favorite ?? current?.favorite ?? false) });
    } else if (key === "Delete") decide({ rejected: !isRejected(review.selected) });
    else decide({ rating: Number(key) });
  }, undefined, ["Enter"]);

  const groups = new Map<string, string[]>();
  for (const id of visible) {
    const day = byId.get(id)?.captured?.slice(0, 10) ?? "Undated";
    const group = groups.get(day);
    if (group) group.push(id);
    else groups.set(day, [id]);
  }

  return <section className="contact-sheet" aria-label="Contact sheet">
    <div className="sheet-toolbar" role="group" aria-label="Tile filter">
      {filters.map(([value, label]) => <button key={value} className="secondary" aria-pressed={filter === value}
        onClick={() => setFilter(value)}>{label}</button>)}
      <strong aria-live="polite">{review.ids.length - rejectedCount} to keep · {rejectedCount} rejected</strong>
      <span style={{ flex: 1 }} />
      {photos.length > 1 && <button className="secondary" disabled={saving}
        title="Pin the selected photo and compare side by side" onClick={compare}>Compare</button>}
    </div>
    {Array.from(groups, ([day, ids]) => <section key={day}>
      <h2>{dayLabel(day)} <small>{ids.length} {ids.length === 1 ? "item" : "items"}</small></h2>
      <div className="grid">{ids.map(id => {
        const item = byId.get(id);
        if (!item) return null;
        const decision = review.decisions[id];
        const rejected = !!decision?.rejected;
        const rating = decision?.rating ?? item.rating;
        const favorite = decision?.favorite ?? item.favorite;
        const marks = [rating > 0 && `${rating}★`, favorite && "♥",
          !item.captured && !rejected && (decision?.year ?? "Needs year")].filter(Boolean).join(" · ");
        return <button key={id} id={id} className={"tile" + (rejected ? " rejected" : "")}
          aria-pressed={id === review.selected} aria-disabled={saving} title={item.name}
          aria-label={[item.name, rejected ? "Rejected" : "Keep", marks].filter(Boolean).join(", ")}
          onClick={() => select(id)}>
          <span className="frame">{item.preview
            ? <img loading="lazy" alt="" src={`/api/inbox/${id}/preview`} />
            : <span className="placeholder">Preview unavailable</span>}
            {item.kind === "video" && <span className="video">▶ Video</span>}
            {rejected && <span className="tag warn">Reject</span>}
          </span>
          <strong>{item.name}</strong>
          <span className="caption">{item.captured?.slice(11) || (item.captured ? "Time unknown" : "Date unknown")}
            {id === review.selected && <span>Selected</span>}</span>
          <span className="film-mark">{marks || (rejected ? "Rejected" : "Keep")}</span>
        </button>;
      })}</div>
    </section>)}
    <p className="film-mark">{shortcutHint} · Del Reject · Enter Large preview · Esc closes the preview</p>
  </section>;
}
