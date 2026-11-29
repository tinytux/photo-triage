import { useState } from "react";

export function Media({ name, kind, source, poster }: {
  name: string; kind: "photo" | "video"; source: string; poster?: string;
}) {
  const [compatible, setCompatible] = useState(false);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  if (failed) return <div className="media-stage fallback">
    {poster && <img src={poster} alt="" />}
    <span>{kind === "video" ? "Playback unavailable" : "Large preview unavailable"}</span>
  </div>;

  return <div className="media-stage">
    {kind === "photo" ? <img src={source} alt={name}
      onLoad={() => setLoading(false)} onError={() => setFailed(true)} /> :
      <video key={String(compatible)} src={source + (compatible ? (source.includes("?") ? "&" : "?") + "compatible=true" : "")}
        poster={poster}
        controls playsInline preload="auto" aria-label={name}
        onLoadedData={() => setLoading(false)} onError={() => {
          if (compatible) setFailed(true);
          else { setCompatible(true); setLoading(true); }
        }} />}
    {loading && <span className="loading-media">{compatible ? "Preparing a playable copy…" : "Loading preview…"}</span>}
  </div>;
}
