import { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import "./style.css";

import { LargePreview, type Item, type Review } from "./LargePreview";
import { ContactSheet } from "./ContactSheet";
import { DayGrid, type Burst } from "./DayGrid";

import { Trash } from "./Trash";
import { Duplicates } from "./Duplicates";
import { YearAlbums } from "./YearAlbums";
import { PublicationPreview, type Publication } from "./PublicationPreview";

type Inbox = { items: Item[]; bursts: Burst[]; selected: string | null; review: Review | null };
type Scan = { running: boolean; added: number; checked: number; issues: number; messages: string[]; inputs: string[] };

async function request(url: string, method = "GET", body?: object): Promise<Response> {
  const options: RequestInit = { method, cache: "no-store" };
  if (body) {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body);
  }
  const response = await fetch(url, options);
  if (response.status === 409) throw new Error((await response.json()).detail);
  if (!response.ok) throw new Error(`Request failed (${response.status})`);
  return response;
}

async function json<T>(url: string, method = "GET"): Promise<T> {
  return (await request(url, method)).json();
}

const dateFormat = new Intl.DateTimeFormat(undefined, {
  weekday: "long", day: "numeric", month: "long", year: "numeric", timeZone: "UTC",
});

function dayLabel(day: string) {
  return day === "Undated" ? day : dateFormat.format(new Date(day + "T12:00:00Z"));
}

const shortDate = new Intl.DateTimeFormat(undefined, {
  day: "numeric", month: "short", year: "numeric", timeZone: "UTC",
});
function rangeLabel(first: string | null, last: string | null) {
  if (first === null || last === null) return "Undated";
  const format = (day: string) => shortDate.format(new Date(day + "T12:00:00Z"));
  return first === last ? format(first) : format(first) + " – " + format(last);
}

function PhotoTriage() {
  const [inbox, setInbox] = useState<Inbox | null>(null);
  const [scan, setScan] = useState<Scan | null>(null);
  const [error, setError] = useState("");
  const [summary, setSummary] = useState<Publication | null>(null);
  const [saving, setSaving] = useState(false);
  const [overlay, setOverlay] = useState(false);
  const [cycle, setCycle] = useState(0);
  const [draft, setDraft] = useState<string[]>([]);
  const restored = useRef(false);
  const selectionVersion = useRef(0);

  const review = inbox?.review;
  const reviewTitle = review?.duplicate ? "Duplicates review"
    : review && (review.burst ? "Burst review · " : "Review · ") + rangeLabel(review.first, review.last);
  const currentSummary = summary?.review_id === review?.id ? summary : null;
  const publishing = !!(currentSummary || review?.publication);
  const reviewing = review?.view === "review";
  const selected = reviewing ? review.selected : inbox?.selected;
  const [first, last = first] = [...draft].sort();

  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    async function refresh(first: boolean) {
      try {
        const status = await json<Scan>("/api/scan");
        if (!active) return;
        setScan(status);
        if (first || !status.running) {
          const version = selectionVersion.current;
          const snapshot = await json<Inbox>("/api/inbox");
          if (!active) return;
          setInbox(previous => ({
            ...snapshot,
            review: version === selectionVersion.current ? snapshot.review : previous?.review ?? null,
            selected: version === selectionVersion.current ? snapshot.selected : previous?.selected ?? null,
          }));
        }
        if (status.running) timer = setTimeout(() => void refresh(false), 700);
      } catch {
        if (active) setError("Could not load the inbox. Check that Photo Triage is running and retry.");
      }
    }
    void refresh(true);
    return () => { active = false; clearTimeout(timer); };
  }, [cycle]);

  useEffect(() => {
    if (selected && !restored.current) {
      document.getElementById(selected)?.scrollIntoView({ block: "nearest" });
      restored.current = true;
    }
  }, [inbox, selected]);

  async function rescan() {
    setError("");
    try {
      setScan(await json<Scan>("/api/scan", "POST"));
      setCycle(n => n + 1);
    } catch {
      setError("Could not start the scan. Check the connection and retry.");
    }
  }

  async function changeReview(url: string, method: string, body?: object) {
    if (saving) return;
    setSaving(true);
    setError("");
    try {
      const result = await request(url, method, body);
      const updated: Review | null = result.status === 204 ? null : await result.json();
      restored.current = updated?.view === review?.view;
      selectionVersion.current++;
      setInbox(previous => previous && { ...previous, review: updated });
      setDraft([]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save the review. Try again.");
      setCycle(n => n + 1);
    } finally {
      setSaving(false);
    }
  }

  async function publish(confirm: boolean) {
    if (saving || !review) return;
    setSaving(true);
    setError("");
    const url = `/api/reviews/${review.id}/publication`;
    try {
      if (confirm && summary) {
        await request(url, "POST");
        selectionVersion.current++;
        setInbox(await json<Inbox>("/api/inbox"));
        setSummary(null);
      } else {
        setSummary(await json<Publication>(url));
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Publication incomplete. Try again.");
      setSummary(null);
      setCycle(n => n + 1);
    } finally {
      setSaving(false);
    }
  }

  async function select(id: string) {
    if (reviewing) {
      await changeReview(`/api/reviews/${review.id}/selection/${id}`, "PUT");
      return;
    }
    if (saving) return;
    setSaving(true);
    setError("");
    restored.current = true;
    try {
      await request(`/api/inbox/${id}/selection`, "PUT");
      selectionVersion.current++;
      setInbox(previous => previous && { ...previous, selected: id });
    } catch {
      setError("Could not save your place. Select the item again to retry.");
    } finally {
      setSaving(false);
    }
  }

  const groups = new Map<string, Item[]>();
  const burstByFirst = new Map(inbox?.bursts?.map(burst => [burst.ids[0], burst]));
  let rangeCount = 0;
  for (const item of reviewing || publishing ? [] : (inbox?.items ?? [])) {
    const day = item.captured?.slice(0, 10) ?? "Undated";
    if (first && day !== "Undated" && day >= first && day <= last) rangeCount++;
    const group = groups.get(day);
    if (group) group.push(item);
    else groups.set(day, [item]);
  }
  const needsInput = scan && !scan.running && !scan.issues && scan.inputs.length === 0;
  return <>

    <main>
      <div className="heading">
        <div><h1>{publishing ? "Finish and publish" : reviewing ? reviewTitle : "Review inbox"}</h1>
          <p role="status">{publishing && reviewTitle && reviewTitle + " · "}{needsInput ? "Waiting for an input folder" : scan?.running ? `Scanning inputs · ${scan.checked} checked` : scan
            ? `Scan complete · ${scan.added} added` : "Opening inbox…"}</p></div>
        {!needsInput && <button className="scan" disabled={scan?.running && !error} onClick={rescan}>Scan again</button>}
      </div>
      {error && <p role="alert" className="notice">{error}</p>}
      {!!scan?.issues && <details className="notice"><summary>{scan.issues} scan {scan.issues === 1 ? "issue" : "issues"}</summary>
        <ul>{scan.messages.map((message, i) => <li key={i}>{message}</li>)}</ul></details>}
      {inbox && !reviewing && !publishing && <div className="total">{inbox.items.length} pending</div>}
      {review && publishing ? <PublicationPreview summary={currentSummary} confirmed={!!review.publication}
        saving={saving} publish={publish} back={() => setSummary(null)} /> : review ? <div className="range-tools">
        <div><strong>{reviewing ? "Saved place" : "Saved review · " + rangeLabel(review.first, review.last)}</strong>
          <p>Item {review.ids.indexOf(review.selected) + 1} of {review.ids.length}</p></div>
        <button className="scan" disabled={saving}
          onClick={() => changeReview(`/api/reviews/${review.id}/view/${reviewing ? "inbox" : "review"}`, "PUT")}>
          {reviewing ? "Pause review" : "Resume review"}</button>
        {reviewing && <button className="scan" disabled={saving} onClick={() => publish(false)}>Finish and publish</button>}
        {reviewing && <button className="secondary" disabled={saving} title="Discard this review and all its draft decisions"
          onClick={() => changeReview(`/api/reviews/${review.id}`, "DELETE")}>Abort review</button>}
      </div> : groups.size > (groups.has("Undated") ? 1 : 0) && <div className="range-tools">
        <div><strong>{first ? rangeLabel(first, last) : "Choose a day to review"}</strong>
          <p>{draft.length === 1 ? "Start with this day or select an end day." : "Select day headings to choose a range."}</p></div>
        <button className="scan" disabled={saving || !rangeCount}
          onClick={() => changeReview("/api/reviews", "POST", {first, last, count: rangeCount})}>
          Start review · {rangeCount} {rangeCount === 1 ? "item" : "items"}</button>
      </div>}
      {needsInput && <section className="empty setup">
        <h2>Connect an input folder</h2>
        <p>In <code>pt2/.env</code>, set <code>PT2_PHONE_DIR</code> to the full path of your PhotoSync folder.
          For files received on this laptop, use <code>PT2_RECEIVED_DIR</code>. Either folder is enough.</p>
        <p>From the repository root, apply the settings and refresh this page.</p>
        <pre>docker compose -f pt2/compose.yaml up -d --wait app</pre>
      </section>}
      {inbox && !inbox.items.length && scan && !scan.running && !needsInput && !scan.issues &&
        <div className="empty"><p>No photos or videos found in the scanned folders.</p>
          <p>{scan.inputs.join(" · ")}</p><p>After your next transfer, choose <strong>Scan again</strong>.</p></div>}
      {reviewing && inbox && !publishing && <>
        <ContactSheet review={review} items={inbox.items} saving={saving} error={error} keysActive={!overlay}
          select={select} dayLabel={dayLabel} openPreview={() => setOverlay(true)}
          compare={() => void (async () => {
            const photos = review.ids.filter(id => inbox.items.find(item => item.id === id)?.kind === "photo");
            if (photos.length < 2) return;
            const target = photos.includes(review.selected) ? review.selected : photos[0];
            if (target !== review.selected) {
              await changeReview(`/api/reviews/${review.id}/selection/${target}`, "PUT");
            }
            await changeReview(`/api/reviews/${review.id}/reference/${target}`, "PUT");
            setOverlay(true);
          })()}
          decide={(change, advanceOnReject) => changeReview(
            `/api/reviews/${review.id}/items/${review.selected}${advanceOnReject ? "?advance_on_reject=true" : ""}`, "PATCH", change)} />
        {overlay && <LargePreview review={review} items={inbox.items} saving={saving} error={error} select={select}
          onClose={() => setOverlay(false)}
          setReference={id => changeReview(`/api/reviews/${review.id}/reference${id ? "/" + id : ""}`, id ? "PUT" : "DELETE")}
          decide={(change, advanceOnReject) => changeReview(
            `/api/reviews/${review.id}/items/${review.selected}${advanceOnReject ? "?advance_on_reject=true" : ""}`, "PATCH", change)} />}
      </>}
      {Array.from(groups, ([day, items]) => {
        const label = dayLabel(day);
        const bursts = items.flatMap(item => burstByFirst.get(item.id) ?? []);
        const inRange = !!first && day >= first && day <= last;
        return <section key={day} className={inRange ? "picked-day" : undefined}>
        <h2>{!review && day !== "Undated" ? <button className="day-pick" disabled={saving}
          aria-pressed={inRange} onClick={() => setDraft(current => current.length === 1 ? [current[0], day] : [day])}>
          {label}</button> : label}
          <small>{items.length} {items.length === 1 ? "item" : "items"}{bursts.length > 0 && ` · ${bursts.length} ${bursts.length === 1 ? "burst" : "bursts"}`}</small>
          {!review && day === "Undated" && <button className="day-pick" disabled={saving}
            onClick={() => changeReview("/api/reviews", "POST", {undated: true, count: items.length})}>
            Review undated items</button>}</h2>
        <DayGrid items={items} bursts={bursts} selected={selected} saving={saving} select={select}
          compare={(ids, reference) => changeReview("/api/reviews", "POST", {ids, reference})}
          resume={review ? () => changeReview(`/api/reviews/${review.id}/view/review`, "PUT") : undefined} />
      </section>; })}
    </main>
  </>;
}

function App() {
  const [view, setView] = useState(window.location.hash);
  const gallery = view === "#accepted-years";
  const trash = view === "#trash";
  const dup = view === "#duplicates";
  useEffect(() => {
    const navigate = () => setView(window.location.hash);
    window.addEventListener("hashchange", navigate);
    return () => window.removeEventListener("hashchange", navigate);
  }, []);
  return <>
    <header><span>Photo Triage</span><nav aria-label="Main navigation">
      <a href="#inbox" aria-current={!gallery && !trash && !dup ? "page" : undefined}>Review inbox</a>
      <a href="#accepted-years" aria-current={gallery ? "page" : undefined}>Accepted years</a>
      <a href="#duplicates" aria-current={dup ? "page" : undefined}>Duplicates</a>
      <a href="#trash" aria-current={trash ? "page" : undefined}>Trash</a>
    </nav></header>
    {trash ? <Trash /> : dup ? <Duplicates /> : gallery ? <YearAlbums /> : <PhotoTriage />}
  </>;
}

createRoot(document.getElementById("root")!).render(<App />);
