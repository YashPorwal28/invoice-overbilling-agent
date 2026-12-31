"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";

export function CheckButton({ invoiceId, label }: { invoiceId: string; label: string }) {
  const router = useRouter();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");

  async function start() {
    setPending(true);
    setError("");
    try {
      await api.startRun(invoiceId);
    } catch (e) {
      setError((e as Error).message);
    }
    // Also after a failure: a 409 means a check is already running and the page should show it.
    router.refresh();
    setPending(false);
  }

  return (
    <div>
      <button className="button button-primary" onClick={start} disabled={pending}>
        {pending ? "Starting…" : label}
      </button>
      {error && (
        <p role="alert" className="mt-2 font-medium">
          {error}
        </p>
      )}
    </div>
  );
}

/** Refreshes the page once the run leaves "running". */
export function RunPoller({ runId }: { runId: string }) {
  const router = useRouter();
  const [unreachable, setUnreachable] = useState(false);

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout>;
    let stopped = false;
    async function poll() {
      try {
        const run = await api.run(runId);
        if (stopped) return;
        setUnreachable(false);
        if (run.status !== "running") {
          router.refresh();
          return;
        }
      } catch {
        if (stopped) return;
        setUnreachable(true);
      }
      timer = setTimeout(poll, 1500);
    }
    poll();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [runId, router]);

  return (
    <p role="status">
      {unreachable
        ? "Cannot reach the checking service. Still trying."
        : "Checking this invoice against its contract. This page updates when it is done."}
    </p>
  );
}
