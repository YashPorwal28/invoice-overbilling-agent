"use client";

import { useRouter } from "next/navigation";
import { useRef, useState } from "react";
import { api, ApiError, submissionKey } from "@/lib/api";
import { dateTime } from "@/lib/format";
import { REVIEW_ACTION } from "@/lib/labels";
import type { Decision, ReviewAction, ReviewRequest, Run } from "@/lib/types";

const ACCEPT: Record<Decision, string> = {
  approve: "Accept and approve",
  dispute: "Accept and dispute",
  insufficient_evidence: "Accept and put on hold",
};

export function DecisionForm({ run }: { run: Run }) {
  const router = useRouter();
  const [reviewer, setReviewer] = useState("");
  const [comment, setComment] = useState("");
  const [disputeText, setDisputeText] = useState(run.dispute_draft ?? "");
  const [editing, setEditing] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  // Retrying the same submission after a lost reply reuses its key, so it is applied once.
  const submission = useRef({ body: "", key: "" });

  if (run.review) {
    const { review } = run;
    return (
      <section id="decision">
        <h2>Decision</h2>
        <p>
          <strong>{review.reviewer}</strong> {REVIEW_ACTION[review.action]} on{" "}
          {dateTime(review.created_at)}.
        </p>
        {review.comment && <p className="mt-1">Comment: {review.comment}</p>}
        {review.dispute_text && (
          <p className="mt-2 max-w-prose whitespace-pre-wrap border border-rule bg-sheet p-4">
            {review.dispute_text}
          </p>
        )}
        {error && (
          <p role="alert" className="mt-2 font-medium">
            {error}
          </p>
        )}
      </section>
    );
  }
  if (run.status !== "awaiting_review") return null;

  async function submit(action: ReviewAction) {
    if (!reviewer.trim()) {
      setError("Enter your name before deciding.");
      document.getElementById("reviewer")?.focus();
      return;
    }
    if (action === "edit" && !disputeText.trim()) {
      setError("Write the dispute text first.");
      return;
    }
    const request: ReviewRequest = {
      action,
      reviewer: reviewer.trim(),
      comment: comment.trim(),
      ...(action === "edit" && { dispute_text: disputeText }),
    };
    const body = JSON.stringify(request);
    if (submission.current.body !== body) submission.current = { body, key: submissionKey() };

    setPending(true);
    setError("");
    try {
      await api.review(run.id, request, submission.current.key);
      router.refresh();
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        setError(
          "Your decision was not recorded: this check has already been reviewed or can no longer be reviewed. The page now shows what was decided.",
        );
        router.refresh();
      } else {
        setError(`Your decision may not have been recorded. ${(e as Error).message}`);
      }
      setPending(false);
    }
  }

  return (
    <section id="decision">
      <h2>Your decision</h2>
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="flex flex-col gap-1">
          Your name (required)
          <input
            id="reviewer"
            className="scroll-mt-20"
            autoComplete="name"
            value={reviewer}
            onChange={(e) => setReviewer(e.target.value)}
          />
        </label>
        <label className="flex flex-col gap-1">
          Comment (optional)
          <input value={comment} onChange={(e) => setComment(e.target.value)} />
        </label>
      </div>

      {editing && (
        <label className="mt-3 flex flex-col gap-1">
          Dispute text
          <textarea autoFocus rows={10} value={disputeText} onChange={(e) => setDisputeText(e.target.value)} />
        </label>
      )}

      <div className="mt-4 flex flex-col items-stretch gap-2 sm:flex-row sm:flex-wrap">
        {editing ? (
          <>
            <button className="button button-primary" disabled={pending} onClick={() => submit("edit")}>
              Dispute with this text
            </button>
            <button className="button" disabled={pending} onClick={() => setEditing(false)}>
              Cancel editing
            </button>
          </>
        ) : (
          <>
            <button
              className="button button-primary"
              disabled={pending}
              onClick={() => submit("approve")}
            >
              {ACCEPT[run.decision ?? "insufficient_evidence"]}
            </button>
            <button className="button" disabled={pending} onClick={() => setEditing(true)}>
              {run.dispute_draft ? "Edit letter and dispute" : "Write a dispute"}
            </button>
            <button className="button" disabled={pending} onClick={() => submit("reject")}>
              Reject recommendation
            </button>
          </>
        )}
      </div>
      <p className="mt-2 text-sm text-soft">
        Rejecting puts the invoice on hold to be handled by hand. No decision here sends a message
        or makes a payment.
      </p>
      {pending && <p role="status">Recording your decision…</p>}
      {error && (
        <p role="alert" className="mt-2 font-medium">
          {error}
        </p>
      )}
    </section>
  );
}
