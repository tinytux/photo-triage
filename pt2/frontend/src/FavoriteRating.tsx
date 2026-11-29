export type MetadataChange = { favorite: boolean } | { rating: number };

export function FavoriteRating({ favorite, rating, saving, decide }: {
  favorite: boolean; rating: number; saving: boolean; decide: (change: MetadataChange) => void;
}) {
  return <>
    <button className="secondary favorite" disabled={saving} aria-pressed={favorite}
      onClick={() => decide({ favorite: !favorite })}>{favorite ? "♥" : "♡"} Favorite</button>
    <label>Rating <select value={rating} disabled={saving}
      onChange={event => decide({ rating: Number(event.target.value) })}>
      <option value={0}>Unrated</option>
      {[1, 2, 3, 4, 5].map(n => <option key={n} value={n}>{n} {n === 1 ? "star" : "stars"}</option>)}
    </select></label>
  </>;
}
