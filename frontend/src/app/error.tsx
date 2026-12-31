"use client";

export default function ErrorPage({ retry }: { retry: () => void }) {
  return (
    <div className="max-w-prose space-y-3">
      <h1>This page could not be loaded</h1>
      <p>The checking service did not answer as expected. Make sure it is running, then retry.</p>
      <button className="button" onClick={retry}>
        Retry
      </button>
    </div>
  );
}
