import { useEffect, useRef } from "react";

import { FavoriteRating } from "./FavoriteRating";
import { shortcutHint, usePreviewKeys } from "./previewKeys";
import { Media } from "./Media";
import type { DuplicateReference } from "./Duplicates";

export type Item = {
  id: string; name: string; kind: "photo" | "video"; captured: string | null;
  preview: boolean; rating: number; favorite: boolean;
};
export type Decision = { rejected: boolean; favorite: boolean; rating: number; year: string };
export type Review = {
  id: string; first: string | null; last: string | null; ids: string[]; selected: string;
  burst?: boolean; duplicate?: boolean; reference?: string | DuplicateReference | null; publication?: object;
  view: "inbox" | "review"; decisions: Record<string, Partial<Decision>>;
};
type Props = {
  review: Review; items: Item[]; saving: boolean; error: string;
  select: (id: string) => void; decide: (change: Partial<Decision>, advanceOnReject?: boolean) => void;
  setReference: (id: string | null) => void; onClose?: () => void;
};

function ReviewMedia({ reviewId, item }: { reviewId: string; item: Item }) {
  return <Media name={item.name} kind={item.kind} source={`/api/reviews/${reviewId}/items/${item.id}/media`}
    poster={item.preview ? `/api/inbox/${item.id}/preview` : undefined} />;
}

function ComparisonPane({ label, item, review }: { label: string; item: Item; review: Review }) {
  const draft = review.decisions[item.id];
  const rating = draft?.rating ?? item.rating;
  return <figure aria-label={label}>
    <figcaption><strong>{label}</strong><span>{draft?.rejected ? "Reject" : "Keep"}
      {rating > 0 && ` · ${rating} ★`}{(draft?.favorite ?? item.favorite) && " · ♥ Favorite"}</span></figcaption>
    <ReviewMedia key={item.id} reviewId={review.id} item={item} />
    <div className="comparison-caption"><strong>{item.name}</strong><small>{item.captured?.replace("T", " ") ?? "Undated"}</small></div>
  </figure>;
}

// A duplicate-group reference can live outside the review membership: a pending item,
// a published keeper served read-only from its year folder, or a rejected original
// whose bytes are gone (context only).
function ExternalReferencePane({ label, review, reference }: { label: string; review: Review; reference: DuplicateReference }) {
  let media;
  if (reference.kind === "pending") {
    media = <Media name={reference.name ?? ""} kind="photo"
      source={`/api/reviews/${review.id}/items/${reference.hash}/media`}
      poster={`/api/inbox/${reference.hash}/preview`} />;
  } else if (reference.kind === "published") {
    const url = `/api/albums/${reference.year}/media?name=${encodeURIComponent(reference.name ?? "")}`;
    media = <Media name={reference.name ?? ""} kind="photo" source={url} poster={url + "&thumbnail=true"} />;
  } else {
    media = <div className="media-stage fallback"><span>Original was rejected · no image retained</span></div>;
  }
  return <figure aria-label={label}>
    <figcaption><strong>{label}</strong>
      <span>{reference.kind === "published" ? `Published · ${reference.year}/` : "Previously rejected"}</span></figcaption>
    {media}
    <div className="comparison-caption"><strong>{reference.name}</strong>
      <small>{reference.kind === "pending" ? (reference.captured?.replace("T", " ") ?? "Undated") : "—"}</small></div>
  </figure>;
}

export function LargePreview({ review, items, saving, error, select, decide, setReference, onClose }: Props) {
  const strip = useRef<HTMLDivElement>(null);
  const byId = new Map(items.map(item => [item.id, item]));
  const current = byId.get(review.selected);
  const refObj = typeof review.reference === "object" && review.reference ? review.reference : undefined;
  const refId = typeof review.reference === "string" ? review.reference : refObj?.hash ?? null;
  const reference = refId ? byId.get(refId) : undefined;
  const externalRef = refObj && !byId.get(refObj.hash) ? refObj : undefined;
  const photos = review.ids.filter(id => byId.get(id)?.kind === "photo");
  const candidates = reference ? photos.filter(id => id !== reference.id) : review.ids;
  const index = candidates.indexOf(review.selected);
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
  useEffect(() => { heading.current?.focus({ preventScroll: true }); }, [review.selected, refId]);
  usePreviewKeys(!!current, saving, error, key => {
    if (key === "Escape" && onClose) onClose();
    else if (key === "ArrowLeft" || key === "ArrowRight") {
      const next = candidates[index + (key === "ArrowLeft" ? -1 : 1)];
      if (next) select(next);
    } else if (key === " ") decide({ favorite: !decision.favorite });
    else if (key === "Delete") decide({ rejected: !decision.rejected }, !decision.rejected);
    else decide({ rating: Number(key) });
  }, undefined, ["Escape"]);
  if (!current) return <p role="alert">The selected item is unavailable.</p>;
  const sheet = <section className="large-preview" aria-label="Large preview">
    <div className="preview-heading"><h2 ref={heading} tabIndex={-1}>{reference || externalRef ? "Compare photos" : current.name}</h2>
      {onClose && <button className="secondary" disabled={saving} onClick={onClose}>Close · Esc</button>}
      {current.kind === "photo" && photos.length > 1 && <div className="decision-controls">
        <button className="secondary" disabled={saving} onClick={() => setReference(current.id)}>
          {reference ? "Pin this candidate" : "Pin as reference"}</button>
        {(reference || externalRef) && <button className="secondary" disabled={saving} onClick={() => setReference(null)}>Close comparison</button>}
      </div>}
      <strong aria-live="polite">{review.ids.length - rejected} to keep · {rejected} rejected</strong></div>
    {reference || externalRef ? <div className="comparison-pair">
      {externalRef
        ? <ExternalReferencePane label="Pinned reference" review={review} reference={externalRef} />
        : reference && <ComparisonPane label="Pinned reference" item={reference} review={review} />}
      <ComparisonPane label="Reviewing" item={current} review={review} />
    </div> : <ReviewMedia key={current.id} reviewId={review.id} item={current} />}
    <div className="decision-bar">
      <div role="group" aria-label="Review decisions" className="decision-controls">
        <button className="secondary reject" disabled={saving} aria-pressed={decision.rejected}
          aria-keyshortcuts="Delete" onClick={() => decide({ rejected: !decision.rejected }, !!(reference || externalRef) && !decision.rejected)}>{decision.rejected ? "Undo rejection" : "Reject"}</button>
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
        <button className="secondary" disabled={saving || index === 0} onClick={() => select(candidates[index - 1])}>Previous</button>
        <button className="secondary" disabled={saving || index === candidates.length - 1} onClick={() => select(candidates[index + 1])}>Next</button>
      </div>
    </div>
    <p className="film-mark">{shortcutHint} · Del {decision.rejected ? "Undo rejection" : index + 1 < candidates.length ? "Reject and go to next" : "Reject"}</p>
    <div className="filmstrip" aria-label="Review thumbnails" ref={strip}>
      {(reference ? photos : review.ids).map(id => {
        const item = byId.get(id);
        if (!item) return null;
        const d = review.decisions[id];
        const marks = [id === reference?.id && "Pinned", d?.rejected && "Rejected", !item.captured && !d?.rejected && (d?.year ?? "Needs year"),
          (d?.favorite ?? item.favorite) && "♥",
          (d?.rating ?? item.rating) > 0 && (d?.rating ?? item.rating) + "★"].filter(Boolean).join(" · ");
        return <button key={id} className="tile" title={item.name} aria-pressed={id === current.id}
          disabled={id === reference?.id} aria-disabled={saving || id === reference?.id} onClick={() => select(id)}>
          <span className="frame">
            {item.preview && <img loading="lazy" src={`/api/inbox/${id}/preview`} alt="" />}
            {item.kind === "video" && <span className="video">▶ Video</span>}
          </span>
          <strong>{item.name}</strong><span className="film-mark">{marks || "Keep"}</span>
        </button>;
      })}
    </div>
  </section>;
  return onClose ? <div className="overlay" role="dialog" aria-modal="true" aria-label="Large preview">{sheet}</div> : sheet;
}
