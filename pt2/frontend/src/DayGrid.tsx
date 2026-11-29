import { useState } from "react";
import type { Item } from "./LargePreview";

export type Burst = { ids: string[]; device: string };
type GridProps = {
  items: Item[]; bursts: Burst[]; selected?: string | null; saving: boolean;
  select: (id: string) => void; compare: (ids: string[], reference: string) => void;
  resume?: () => void;
};

function Tile({ item, selected, saving, select }: Pick<GridProps, "selected" | "saving" | "select"> & { item: Item }) {
  return <button id={item.id} className="tile" aria-pressed={selected === item.id} aria-disabled={saving}
    title={item.name} onClick={() => select(item.id)}>
    <span className="frame">{item.preview
      ? <img loading="lazy" alt="" src={`/api/inbox/${item.id}/preview`} />
      : <span className="placeholder">Preview unavailable</span>}
      {item.kind === "video" && <span className="video">▶ Video</span>}
    </span>
    <strong>{item.name}</strong>
    <span className="caption">{item.captured?.slice(11) || (item.captured ? "Time unknown" : "Date unknown")}
      {selected === item.id && <span>Selected</span>}</span>
  </button>;
}

function BurstStrip({ items, burst, selected, saving, select, compare, resume }: Omit<GridProps, "bursts"> & { burst: Burst }) {
  const [expanded, setExpanded] = useState(true);
  const first = items[0], last = items[items.length - 1];
  const reference = items.find(item => item.id === selected) ?? first;
  const stripId = "burst-" + first.id;
  return <section className="burst-strip" aria-label={`Burst of ${items.length} photos`}>
    <div className="burst-heading"><div><strong>Burst · {items.length} photos</strong>
      <small>{first.captured?.slice(11)}–{last.captured?.slice(11)} · {burst.device}</small></div>
      <button className="secondary" aria-expanded={expanded} aria-controls={stripId}
        onClick={() => setExpanded(!expanded)}>{expanded ? "Collapse" : "Expand"}</button></div>
    <div id={stripId} hidden={!expanded}>
      <div className="grid">{items.map(item => <Tile key={item.id} item={item} selected={selected} saving={saving} select={select} />)}</div>
      <div className="burst-actions">{resume ?
        <button className="secondary" disabled={saving} onClick={resume}>Resume existing review</button> :
        <><button className="scan" disabled={saving} onClick={() => compare(burst.ids, reference.id)}>Compare {items.length} photos</button>
          <span>Reference · {reference.name}</span></>}</div>
    </div>
  </section>;
}

export function DayGrid({ items, bursts, ...actions }: GridProps) {
  const starts = new Map(bursts.map(burst => [burst.ids[0], burst]));
  const tiles = [];
  for (let i = 0; i < items.length;) {
    const item = items[i], burst = starts.get(item.id);
    if (burst) {
      tiles.push(<BurstStrip key={item.id} burst={burst} items={items.slice(i, i + burst.ids.length)} {...actions} />);
      i += burst.ids.length;
    } else {
      tiles.push(<Tile key={item.id} item={item} {...actions} />);
      i++;
    }
  }
  return <div className="grid">{tiles}</div>;
}
