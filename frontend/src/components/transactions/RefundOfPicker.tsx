import { useEffect, useRef, useState } from "react";
import { X } from "lucide-react";
import { fetchTransactions } from "@/api/transactions";
import { Input } from "@/components/ui/Input";
import { formatCurrency, formatTransactionDate } from "@/lib/format";
import { useTranslation } from "@/lib/i18n";
import type { RefundAllocationInput, RefundOfSummary, Transaction } from "@/types";

const REFUND_OF_INPUT_ID = "refund_of";

/** Display name for a linked purchase — never a bare numeric id when text exists. */
export function purchaseLabel(purchase: {
  id: number;
  description?: string | null;
  merchant?: string | null;
}): string {
  const description = purchase.description?.trim();
  if (description) return description;
  const merchant = purchase.merchant?.trim();
  if (merchant) return merchant;
  return `#${purchase.id}`;
}

export interface RefundAllocationRow extends RefundAllocationInput {
  summary: RefundOfSummary;
}

interface RefundOfPickerProps {
  rows: RefundAllocationRow[];
  onChange: (rows: RefundAllocationRow[]) => void;
  /** Refund total — used to show unallocated surplus as income. */
  refundAmount: string;
  onOpenLinked?: (id: number) => void;
  disabled?: boolean;
}

const SEARCH_DEBOUNCE_MS = 300;

function toSummary(tx: Transaction): RefundOfSummary {
  return {
    id: tx.id,
    description: tx.description,
    merchant: tx.merchant,
    date: tx.date,
    amount: tx.amount,
  };
}

export function RefundOfPicker({
  rows,
  onChange,
  refundAmount,
  onOpenLinked,
  disabled = false,
}: RefundOfPickerProps) {
  const { t } = useTranslation();
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(false);
  const [results, setResults] = useState<Transaction[]>([]);
  const [loading, setLoading] = useState(false);
  const requestIdRef = useRef(0);

  const linkedIds = new Set(rows.map((row) => row.expense_transaction_id));
  const allocated = rows.reduce((sum, row) => sum + (Number(row.amount) || 0), 0);
  const refundTotal = Number(refundAmount) || 0;
  const unallocated = Math.max(0, Math.round((refundTotal - allocated) * 100) / 100);

  useEffect(() => {
    const trimmed = query.trim();
    if (!trimmed) {
      setResults([]);
      setLoading(false);
      return;
    }
    const timer = window.setTimeout(() => {
      const requestId = ++requestIdRef.current;
      setLoading(true);
      void fetchTransactions({ search: trimmed, type: "expense", page_size: 15 })
        .then((page) => {
          if (requestId !== requestIdRef.current) return;
          setResults(page.items.filter((item) => !linkedIds.has(item.id)));
        })
        .catch(() => {
          if (requestId !== requestIdRef.current) return;
          setResults([]);
        })
        .finally(() => {
          if (requestId === requestIdRef.current) setLoading(false);
        });
    }, SEARCH_DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
  }, [query, rows]);

  function addPurchase(tx: Transaction) {
    const summary = toSummary(tx);
    const remainingHint = Number(tx.amount) || 0;
    onChange([
      ...rows,
      {
        expense_transaction_id: tx.id,
        amount: remainingHint > 0 ? remainingHint.toFixed(2) : "",
        summary,
      },
    ]);
    setQuery("");
    setOpen(false);
    setResults([]);
  }

  function updateAmount(expenseId: number, amount: string) {
    onChange(rows.map((row) => (row.expense_transaction_id === expenseId ? { ...row, amount } : row)));
  }

  function removeRow(expenseId: number) {
    onChange(rows.filter((row) => row.expense_transaction_id !== expenseId));
  }

  return (
    <div className="space-y-2">
      {rows.length > 0 && (
        <ul className="space-y-2">
          {rows.map((row) => {
            const label = purchaseLabel(row.summary);
            return (
              <li
                key={row.expense_transaction_id}
                className="flex flex-col gap-1.5 rounded-lg border border-border bg-surface-1 p-2 sm:flex-row sm:items-center"
              >
                <div className="min-w-0 flex-1">
                  <button
                    type="button"
                    disabled={disabled || !onOpenLinked}
                    onClick={() => onOpenLinked?.(row.expense_transaction_id)}
                    className="block max-w-full truncate text-left text-sm text-series-1 hover:underline disabled:cursor-default disabled:text-text-primary disabled:no-underline"
                  >
                    {label}
                  </button>
                  <span className="block truncate text-xs text-text-muted">
                    {formatTransactionDate(row.summary.date, true)} ·{" "}
                    {formatCurrency(row.summary.amount)}
                  </span>
                </div>
                <div className="flex items-center gap-1.5">
                  <Input
                    type="number"
                    min="0.01"
                    step="0.01"
                    required
                    disabled={disabled}
                    value={row.amount}
                    onChange={(event) => updateAmount(row.expense_transaction_id, event.target.value)}
                    className="w-28"
                    aria-label={t("transactions.form.refundAllocAmount", { name: label })}
                  />
                  <button
                    type="button"
                    disabled={disabled}
                    aria-label={t("transactions.form.unlinkPurchase")}
                    onClick={() => removeRow(row.expense_transaction_id)}
                    className="rounded-full p-1 text-text-muted hover:bg-surface-2 hover:text-text-primary disabled:opacity-50"
                  >
                    <X size={14} />
                  </button>
                </div>
              </li>
            );
          })}
        </ul>
      )}

      {unallocated > 0 && rows.length > 0 && (
        <p className="text-xs text-text-secondary">
          {t("transactions.form.refundUnallocatedIncome", {
            amount: formatCurrency(unallocated),
          })}
        </p>
      )}

      <div className="relative">
        <Input
          id={REFUND_OF_INPUT_ID}
          disabled={disabled}
          value={query}
          placeholder={t("transactions.form.refundOfPlaceholder")}
          onChange={(event) => {
            setQuery(event.target.value);
            setOpen(true);
          }}
          onFocus={() => setOpen(true)}
          onBlur={() => setTimeout(() => setOpen(false), 120)}
        />
        {open && query.trim() && (
          <ul className="absolute z-10 mt-1 max-h-60 w-full overflow-auto rounded-lg border border-border bg-surface-1 shadow-lg">
            {loading && <li className="px-3 py-2 text-sm text-text-muted">{t("common.loading")}</li>}
            {!loading && results.length === 0 && (
              <li className="px-3 py-2 text-sm text-text-muted">
                {t("transactions.form.refundOfNoResults")}
              </li>
            )}
            {!loading &&
              results.map((tx) => (
                <li key={tx.id}>
                  <button
                    type="button"
                    onMouseDown={(event) => event.preventDefault()}
                    onClick={() => addPurchase(tx)}
                    className="flex w-full flex-col gap-0.5 px-3 py-2 text-left hover:bg-surface-2"
                  >
                    <span className="truncate text-sm text-text-primary">{purchaseLabel(tx)}</span>
                    <span className="truncate text-xs text-text-muted">
                      {formatTransactionDate(tx.date, true)} ·{" "}
                      {formatCurrency(tx.amount, tx.account.currency)}
                      {tx.account?.name ? ` · ${tx.account.name}` : ""}
                    </span>
                  </button>
                </li>
              ))}
          </ul>
        )}
      </div>
    </div>
  );
}
