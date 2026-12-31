"use client";

import { useState } from "react";
import { ClauseText } from "./clause-text";
import { DecisionForm } from "./decision-form";
import { PageImages } from "./page-images";
import { CheckButton, RunPoller } from "./run-controls";
import { decimal, isPositive, money } from "@/lib/format";
import { DECISION, ERROR_TYPE, onLine } from "@/lib/labels";
import type { Finding, Invoice, InvoiceDetail, Run } from "@/lib/types";

export function ReviewWorkspace({ detail }: { detail: InvoiceDetail }) {
  const { invoice, run, extracted } = detail;
  const findings = run?.assessment?.findings ?? [];
  const [selected, setSelected] = useState(0);
  const disputed = findings.flatMap((f) => (f.line_no === null ? [] : [f.line_no]));

  function selectLine(lineNo: number) {
    const index = findings.findIndex((f) => f.line_no === lineNo);
    if (index < 0) return;
    setSelected(index);
    document.getElementById(`finding-${index}`)?.scrollIntoView({ block: "nearest" });
  }

  return (
    <div className="grid items-start gap-x-8 gap-y-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)] lg:grid-rows-[auto_1fr]">
      <div className="lg:col-start-2 lg:row-start-1">
        <Summary invoiceId={invoice.id} run={run} currency={invoice.currency} />
      </div>

      <div className="lg:sticky lg:top-4 lg:col-start-1 lg:row-span-2 lg:row-start-1 lg:max-h-[calc(100vh-2rem)] lg:overflow-y-auto">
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
                      onSelect={() => setSelected(index)}
                    />
                  ))}
                </ol>
              </section>
            )}
            <OpenQuestions run={run} />
          </>
        )}
        {run?.investigation && <InvestigationSteps investigation={run.investigation} />}
        {run?.dispute_draft && (
          <section>
            <h2>Dispute letter</h2>
            <p className="max-w-prose whitespace-pre-wrap border border-rule bg-sheet p-4">
              {run.dispute_draft}
            </p>
          </section>
        )}
        {run && <DecisionForm run={run} />}
      </div>
    </div>
  );
}

function Summary({
  invoiceId,
  run,
  currency,
}: {
  invoiceId: string;
  run: Run | null;
  currency: string;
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
        {run.error && <p className="id">{run.error}</p>}
        <CheckButton invoiceId={invoiceId} label="Check again" />
      </div>
    );
  }

  const { assessment, decision } = run;
  const over = isPositive(assessment.overbilled);
  return (
    <section aria-label="Result">
      <p className="text-soft">Recommendation</p>
      <p className={`text-xl font-semibold ${decision === "approve" ? "text-green" : ""}`}>
        {DECISION[decision]}
      </p>
      <table className="ledger num mt-3">
        <tbody>
          <tr>
            <th>Billed, before tax</th>
            <td className="num">{money(assessment.billed)}</td>
          </tr>
          <tr>
            <th>Allowed, before tax</th>
            <td className="num text-green">{money(assessment.expected)}</td>
          </tr>
          <tr className="total">
            <th>Overbilled, {currency}</th>
            <td className={`num text-2xl leading-tight ${over ? "text-red" : ""}`}>
              {money(assessment.overbilled)}
            </td>
          </tr>
        </tbody>
      </table>
      {decision === "insufficient_evidence" && (
        <p className="mt-2">
          The check could not reach a conclusion. See the open questions; an amount of zero does not
          mean the invoice is correct.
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
          {finding.calculation.map((step, index) => (
            <tr key={index}>
              <td>{step.label}</td>
              <td className="num text-soft">{step.expression}</td>
              <td className="num">{decimal(step.result)}</td>
            </tr>
          ))}
        </tbody>
        <tbody className="border-t border-ink">
          <tr>
            <th colSpan={2}>Billed</th>
            <td className="num">{money(finding.billed)}</td>
          </tr>
          <tr>
            <th colSpan={2}>Less allowed</th>
            <td className="num text-green">{money(finding.expected)}</td>
          </tr>
          <tr className="total">
            <th colSpan={2}>Overbilled</th>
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
              <p>
                <span className="font-semibold">{onLine(question.line_no)}.</span> {question.detail}
              </p>
              {clause && <ClauseText clause={clause} quote={null} />}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function InvestigationSteps({ investigation }: { investigation: NonNullable<Run["investigation"]> }) {
  return (
    <section>
      <h2>Investigation steps</h2>
      <p className="max-w-prose">{investigation.summary}</p>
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
      <p className="mt-2 text-sm text-soft">
        Stopped: {investigation.stop_reason.replaceAll("_", " ")}.
        {investigation.proposed_po && ` Proposed order: ${investigation.proposed_po}.`}
      </p>
    </section>
  );
}
