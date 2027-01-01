"use client";

import { useState } from "react";
import { ClauseText } from "./clause-text";
import { DecisionForm } from "./decision-form";
import { PageImages } from "./page-images";
import { CheckButton, RunPoller } from "./run-controls";
import { decimal, isPositive, money } from "@/lib/format";
import { DECISION, earlyStop, ERROR_TYPE, onLine, openQuestionLabel, REVIEW_ACTION } from "@/lib/labels";
import type { Finding, Invoice, InvoiceDetail, Run } from "@/lib/types";

export function ReviewWorkspace({ detail }: { detail: InvoiceDetail }) {
  const { invoice, run, extracted } = detail;
  const findings = run?.assessment?.findings ?? [];
  const [selected, setSelected] = useState(0);
  const disputed = findings.flatMap((f) => (f.line_no === null ? [] : [f.line_no]));

  // The order the check used, when it is not the one printed on the invoice.
  const otherOrder = run?.investigation?.proposed_po;

  function selectLine(lineNo: number) {
    const index = findings.findIndex((f) => f.line_no === lineNo);
    if (index < 0) return;
    setSelected(index);
    document.getElementById(`finding-${index}`)?.scrollIntoView({ block: "nearest" });
  }

  function selectFinding(index: number) {
    setSelected(index);
    // Bring the line into view inside the invoice panel without moving the page.
    const box = document.getElementById(`box-${findings[index].line_no}`);
    const panel = document.getElementById("invoice-pages");
    if (!box || !panel || panel.scrollHeight <= panel.clientHeight) return;
    const offset = box.getBoundingClientRect().top - panel.getBoundingClientRect().top;
    panel.scrollBy({ top: offset - panel.clientHeight / 3 });
  }

  return (
    <div className="grid items-start gap-x-8 gap-y-6 lg:grid-cols-[minmax(0,min(47%,calc((100vh-5rem)*0.707)))_minmax(0,1fr)] lg:grid-rows-[auto_1fr]">
      <div className="lg:col-start-2 lg:row-start-1">
        <Summary
          invoiceId={invoice.id}
          run={run}
          currency={invoice.currency}
          citedOrder={extracted?.po_reference ?? null}
        />
      </div>

      <div
        id="invoice-pages"
        className="lg:sticky lg:top-4 lg:col-start-1 lg:row-span-2 lg:row-start-1 lg:max-h-[calc(100vh-2rem)] lg:overflow-y-auto"
      >
        <PageImages
          detail={detail}
          disputed={disputed}
          selectedLine={findings[selected]?.line_no ?? null}
          onSelect={selectLine}
        />
      </div>

      <div className="min-w-0 space-y-8 lg:col-start-2 lg:row-start-2">
        {run?.assessment && (
          <>
            {findings.length > 0 && (
              <section>
                <h2>Findings</h2>
                <ol className="space-y-6">
                  {findings.map((finding, index) => (
                    <FindingEntry
                      key={index}
                      id={`finding-${index}`}
                      finding={finding}
                      run={run}
                      invoice={extracted}
                      selected={index === selected}
                      onSelect={() => selectFinding(index)}
                    />
                  ))}
                </ol>
              </section>
            )}
            <OpenQuestions run={run} />
          </>
        )}
        {run?.investigation && (
          <InvestigationSteps investigation={run.investigation} provider={run.provider} />
        )}
        {run?.dispute_draft && run.review?.action !== "edit" && (
          <section>
            <h2>{run.review?.action === "approve" ? "Dispute letter" : "Draft dispute letter"}</h2>
            <p className="max-w-prose whitespace-pre-wrap border border-rule bg-sheet p-4">
              {run.dispute_draft}
            </p>
          </section>
        )}
        {run?.status === "awaiting_review" && findings.length > 0 && run.assessment && (
          <p className="decision-bar sticky bottom-0 z-10 flex flex-wrap items-center justify-between gap-x-4 gap-y-1 border border-ink bg-sheet px-3 py-2">
            <span>
              <strong>{run.decision && DECISION[run.decision]}</strong>
              <span className="num ml-3 font-semibold text-red">
                {invoice.currency} {money(run.assessment.overbilled)}
              </span>{" "}
              overbilled
              {otherOrder && <span className="ml-3 font-semibold">Confirm order {otherOrder}</span>}
            </span>
            <a href="#reviewer">Go to decision</a>
          </p>
        )}
        {/* Mounted once the run has ended, so that the letter starts from its draft. */}
        {run && run.status !== "running" && <DecisionForm key={run.id} run={run} />}
      </div>
    </div>
  );
}

function Summary({
  invoiceId,
  run,
  currency,
  citedOrder,
}: {
  invoiceId: string;
  run: Run | null;
  currency: string;
  citedOrder: string | null;
}) {
  if (!run) {
    return (
      <div className="space-y-3">
        <p>This invoice has not been checked against its contract yet.</p>
        <CheckButton invoiceId={invoiceId} label="Check invoice" />
      </div>
    );
  }
  if (run.status === "running") return <RunPoller runId={run.id} />;
  if (run.status === "failed" || !run.assessment || !run.decision) {
    return (
      <div className="space-y-3">
        <p className="font-semibold">The check did not finish.</p>
        {run.error && <p>{run.error}</p>}
        <CheckButton invoiceId={invoiceId} label="Check again" />
      </div>
    );
  }

  const { assessment, decision, review } = run;
  const unknown = decision === "insufficient_evidence";
  const otherOrder = run.investigation?.proposed_po;
  return (
    <section aria-label="Result">
      <p className="text-soft">Recommendation</p>
      <p className={`text-xl font-semibold ${decision === "approve" ? "text-green" : ""}`}>
        {DECISION[decision]}
      </p>
      {review && (
        <p className="mt-1">
          {review.reviewer} {REVIEW_ACTION[review.action]}. <a href="#decision">See the decision</a>
        </p>
      )}
      {otherOrder && (
        <p className="mt-3 border-2 border-ink bg-mark p-3">
          <strong>Checked against order {otherOrder}</strong>,{" "}
          {citedOrder ? `not ${citedOrder} as printed on the invoice` : "which the invoice does not cite"}
          . Confirm that this is the right order before you decide.
        </p>
      )}
      <table className="ledger num mt-3">
        <tbody>
          {isPositive(assessment.billed) && (
            <tr>
              <th>Billed, before tax</th>
              <td className="num">{money(assessment.billed)}</td>
            </tr>
          )}
          {!unknown && (
            <tr>
              <th>Allowed, before tax</th>
              <td className="num text-green">{money(assessment.expected)}</td>
            </tr>
          )}
          <tr className="total">
            <th>Overbilled, {currency}</th>
            {unknown ? (
              <td className="num">Not determined</td>
            ) : (
              <td
                className={`num text-2xl leading-tight ${isPositive(assessment.overbilled) ? "text-red" : ""}`}
              >
                {money(assessment.overbilled)}
              </td>
            )}
          </tr>
        </tbody>
      </table>
      {decision === "approve" && (
        <p className="mt-2">Nothing is billed above what the contract and records allow.</p>
      )}
      {unknown && (
        <p className="mt-2">
          The check could not reach a conclusion. Settle the open questions before this invoice is
          paid.
        </p>
      )}
      {run.provider === "scripted" && (
        <p className="mt-2 text-sm text-soft">Checked with the scripted demo provider.</p>
      )}
    </section>
  );
}

function FindingEntry({
  id,
  finding,
  run,
  invoice,
  selected,
  onSelect,
}: {
  id: string;
  finding: Finding;
  run: Run;
  invoice: Invoice | null;
  selected: boolean;
  onSelect: () => void;
}) {
  const clause = finding.clause_id ? run.clauses[finding.clause_id] : undefined;
  const line = invoice?.lines.find((l) => l.line_no === finding.line_no);
  const last = finding.calculation.at(-1);
  return (
    <li
      id={id}
      className={`border-l-4 pl-3 ${selected ? "border-red" : "border-rule"}`}
      onClick={onSelect}
    >
      <h3>
        <button
          className="flex w-full flex-wrap items-baseline justify-between gap-x-4 text-left"
          aria-pressed={selected}
          onClick={onSelect}
        >
          <span>
            {ERROR_TYPE[finding.error_type]}, {onLine(finding.line_no).toLowerCase()}
          </span>
          <span className="num text-red">{money(finding.overbilled)} overbilled</span>
        </button>
      </h3>
      {line && (
        <p className="text-sm text-soft">
          {line.description}: {decimal(line.quantity)} {line.unit} at {money(line.unit_price)}
        </p>
      )}
      <p className="mt-2 max-w-prose">{finding.explanation}</p>

      <table className="ledger stack-sum mt-3">
        <caption className="sr-only">Calculation</caption>
        <tbody>
          {finding.calculation.slice(0, -1).map((step, index) => (
            <tr key={index}>
              <td>{step.label}</td>
              <td className="num text-soft">{step.expression}</td>
              <td className="num">{decimal(step.result)}</td>
            </tr>
          ))}
          {/* The last step of every calculation arrives at the overbilled amount. */}
          <tr className="total">
            <th>
              Overbilled
              {last && last.label !== "Overbilled" && (
                <span className="block font-normal text-soft">{last.label}</span>
              )}
            </th>
            <td className="num font-normal text-soft">{last?.expression}</td>
            <td className="num text-red">{money(finding.overbilled)}</td>
          </tr>
        </tbody>
      </table>

      {clause ? (
        <ClauseText clause={clause} quote={finding.quote} />
      ) : (
        <p className="mt-3 text-sm text-soft">
          No contract clause is cited: this follows from the figures and records.
        </p>
      )}
      {finding.record_ids.length > 0 && (
        <p className="mt-2 text-sm text-soft">
          Records used: <span className="id">{finding.record_ids.join(", ")}</span>
        </p>
      )}
    </li>
  );
}

function OpenQuestions({ run }: { run: Run }) {
  const questions = run.assessment?.open_questions ?? [];
  if (questions.length === 0) return null;
  return (
    <section>
      <h2>Open questions</h2>
      <ul className="space-y-4">
        {questions.map((question, index) => {
          const clause = question.clause_id ? run.clauses[question.clause_id] : undefined;
          return (
            <li key={index}>
              <p className="font-semibold">
                {openQuestionLabel(question.code)}, {onLine(question.line_no).toLowerCase()}
              </p>
              <p>{question.detail}</p>
              {clause && <ClauseText clause={clause} quote={null} />}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function InvestigationSteps({
  investigation,
  provider,
}: {
  investigation: NonNullable<Run["investigation"]>;
  provider: string;
}) {
  return (
    <section>
      <h2>Investigation steps</h2>
      {investigation.summary && (
        <>
          <h3 className="text-sm text-soft">
            {provider === "scripted"
              ? "Summary from the scripted demo provider"
              : "Summary, in the model's words"}
          </h3>
          <p className="max-w-prose whitespace-pre-wrap">{investigation.summary}</p>
        </>
      )}
      {investigation.code_notes.length > 0 && (
        <>
          <h3 className="mt-3 text-sm text-soft">Notes added by the code</h3>
          <ul className="max-w-prose">
            {investigation.code_notes.map((note, index) => (
              <li key={index}>{note}</li>
            ))}
          </ul>
        </>
      )}
      <ol className="mt-3 list-decimal space-y-2 pl-6">
        {investigation.steps.map((step, index) => (
          <li key={index}>
            <details>
              <summary>
                <span className="id">{step.tool}</span>{" "}
                <span className="id text-soft">{JSON.stringify(step.arguments)}</span>
              </summary>
              <pre className="id mt-1 whitespace-pre-wrap border border-rule bg-sheet p-2">
                {step.result_excerpt}
              </pre>
            </details>
          </li>
        ))}
      </ol>
      {investigation.stop_reason !== "finished" && (
        <p className="mt-2 font-medium">
          The investigation stopped early: {earlyStop(investigation.stop_reason)}.
        </p>
      )}
    </section>
  );
}
