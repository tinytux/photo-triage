import type { Item } from "./LargePreview";

type PublicationItem = Pick<Item, "id" | "name" | "kind" | "captured" | "preview"> & { rejected: boolean; year?: string | null };
export type Publication = {
  review_id: string; items: PublicationItem[]; keep: number; reject: number;
  token: string; destination: string; blocker: string | null;
};

type Props = {
  summary: Publication | null; confirmed: boolean; saving: boolean;
  publish: (confirm: boolean) => void; back: () => void;
  dayLabel: (day: string) => string;
};

export function PublicationPreview({ summary, confirmed, saving, publish, back, dayLabel }: Props) {
  const days = new Map<string, PublicationItem[]>();
  for (const item of summary?.items ?? []) {
    const day = item.captured?.slice(0, 10) ?? "Undated";
    const group = days.get(day);
    if (group) group.push(item);
    else days.set(day, [item]);
  }
  const years = new Set(summary?.items.filter(item => !item.rejected)
    .map(item => item.captured?.slice(0, 4) ?? item.year));
  const year = years.size === 1 ? [...years][0] : null;
  const directory = summary?.destination.replace(/\/+$/, "") ?? "";
  const output = year ? directory + "/" + year + "/" : summary?.destination;
  const basename = directory.split("/").pop();
  return <div className={confirmed ? "publication-recovery" : "publication-layout"}>
    {!confirmed && <div aria-label="Items in capture order" role="region">
      {Array.from(days, ([day, items]) => <section key={day} className="publication-day">
        <h2>{dayLabel(day)} {day !== "Undated" && <small>Capture order</small>}</h2>
        <div className="publication-grid">{items.map(item =>
          <figure key={item.id}>
            <div className="frame">
              {item.preview ? <img loading="lazy" src={`/api/inbox/${item.id}/preview`} alt="" /> :
                <span className="placeholder">Preview unavailable</span>}
              {item.kind === "video" && <span className="video">▶ Video</span>}
              <span className={"outcome" + (item.rejected ? " rejected" : "")}>{item.rejected ? "× Reject" : "✓ Keep"}</span>
            </div>
            <figcaption><strong>{item.name}</strong><small>{item.captured ? item.captured.slice(11, 16) || "Time unknown" :
              !item.rejected && (item.year ? `Archive · ${item.year}/` : "Needs year")}</small></figcaption>
          </figure>)}</div>
      </section>)}
    </div>}
    <aside className="publication-summary" aria-label="Publication summary">
      <h2>{confirmed ? "Confirmed publication" : "Publication summary"}</h2>
      {summary && <>
        <p className="publication-counts">{summary.keep} to keep · {summary.reject} to reject</p>
        <details><summary>Destination · {basename ? basename + "/" : "/"}{year && year + "/"}</summary><code>{output}</code></details>
      </>}
      <p>{confirmed ? "Resume with the confirmed decisions." :
        "Keepers get XMP sidecars. Rejected triage copies are removed. Source files stay in place."}</p>
      {summary?.blocker && <p role="alert">{summary.blocker}</p>}
      {!confirmed && <button className="secondary" disabled={saving} onClick={back}>Back to review</button>}
      {summary ? <button className="scan" disabled={saving || !!summary.blocker} onClick={() => publish(true)}>
        {saving ? "Publishing…" : confirmed ? "Retry publication" : "Confirm publication"}</button> :
        <button className="scan" disabled={saving} onClick={() => publish(false)}>Resume publication</button>}
    </aside>
  </div>;
}
