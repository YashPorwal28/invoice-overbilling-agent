import Link from "next/link";

export default function NotFound() {
  return (
    <div className="space-y-3">
      <h1>Not found</h1>
      <p>
        There is no invoice or run at this address. <Link href="/">Back to the invoice list</Link>
      </p>
    </div>
  );
}
