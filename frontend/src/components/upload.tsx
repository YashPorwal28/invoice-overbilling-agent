"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { api } from "@/lib/api";

export function Upload() {
  const router = useRouter();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");

  async function upload(input: HTMLInputElement) {
    const file = input.files?.[0];
    if (!file) return;
    setPending(true);
    setError("");
    try {
      const invoice = await api.upload(file);
      router.push(`/invoices/${encodeURIComponent(invoice.id)}`);
    } catch (e) {
      setError((e as Error).message);
      setPending(false);
      input.value = "";
    }
  }

  return (
    <div className="text-sm">
      <label className="button text-base focus-within:outline-2 focus-within:outline-ink">
        {pending ? "Uploading…" : "Upload invoice PDF"}
        <input
          type="file"
          accept="application/pdf"
          className="sr-only"
          disabled={pending}
          onChange={(event) => upload(event.currentTarget)}
        />
      </label>
      <p className="mt-1 text-soft">Up to 5 MB and 10 pages.</p>
      {error && (
        <p role="alert" className="mt-1 max-w-xs font-medium">
          Upload failed. {error}
        </p>
      )}
    </div>
  );
}
