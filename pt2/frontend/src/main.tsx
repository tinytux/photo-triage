import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";

function PhotoTriage() {
  const [message, setMessage] = useState("Checking service…");

  useEffect(() => {
    const controller = new AbortController();

    async function checkService() {
      try {
        const response = await fetch("/healthz", {
          cache: "no-store",
          signal: controller.signal,
        });
        const result: unknown = response.ok ? await response.json() : null;
        const healthy = typeof result === "object" && result !== null
          && "status" in result && result.status === "ok";
        if (!controller.signal.aborted) {
          setMessage(healthy ? "Service ready" : "Service unavailable");
        }
      } catch {
        if (!controller.signal.aborted) {
          setMessage("Service unavailable");
        }
      }
    }

    void checkService();
    return () => controller.abort();
  }, []);

  return (
    <main>
      <h1>Photo Triage v2</h1>
      <p role="status">{message}</p>
    </main>
  );
}

const root = document.getElementById("root");
if (!root) throw new Error("Missing application root");
createRoot(root).render(<PhotoTriage />);
