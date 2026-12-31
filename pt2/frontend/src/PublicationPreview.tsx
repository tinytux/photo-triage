export type Publication = {
  review_id: string; keep: number; reject: number;
  destination: string; years: { year: string; count: number }[]; blocker: string | null;
};

type Props = {
  summary: Publication | null; confirmed: boolean; saving: boolean;
  publish: (confirm: boolean) => void; back: () => void;
};

export function PublicationPreview({ summary, confirmed, saving, publish, back }: Props) {
  return <div className={confirmed ? "publication-recovery" : "publication-dialog"}>
    <aside className="publication-summary" aria-label="Publication summary">
      <h2>{confirmed ? "Publication in progress" : "Publication summary"}</h2>
      {summary && <>
        <p className="publication-counts">{summary.keep} to keep · {summary.reject} to reject</p>
        {summary.years.length > 0 && <ul className="publication-years">
          {summary.years.map(({ year, count }) =>
            <li key={year}><strong>{year}/</strong> · {count} {count === 1 ? "item" : "items"}</li>)}
        </ul>}
        <details><summary>Destination · {summary.destination.split("/").filter(Boolean).pop() ?? ""}/</summary>
          <code>{summary.destination}</code></details>
      </>}
      <p>{confirmed ? "Resume with the saved decisions." :
        "Keepers get XMP sidecars. Rejected triage copies are removed. Source files stay in place."}</p>
      {summary?.blocker && <p role="alert">{summary.blocker}</p>}
      {!confirmed && <button className="secondary" disabled={saving} onClick={back}>Back to review</button>}
      {summary ? <button className="scan" disabled={saving || !!summary.blocker} onClick={() => publish(true)}>
        {saving ? "Publishing…" : confirmed ? "Retry publication" : "Confirm publication"}</button> :
        <button className="scan" disabled={saving} onClick={() => publish(false)}>Resume publication</button>}
    </aside>
  </div>;
}
